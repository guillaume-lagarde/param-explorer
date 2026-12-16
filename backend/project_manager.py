import os
import re
import time
import shutil
import base64
from html.parser import HTMLParser
from PIL import Image
from io import BytesIO

from backend.paths import PATH_EXAMPLES, PATH_TRASH
from backend.explore_annotations import (
    scan_source,
    validate_rows,
    render_parameter_entries,
    render_groups,
    render_annotation,
    rewrite_annotations,
    find_assignments,
    apply_random_hints,
    neutralize_lines,
    function_code,
)

# ------------------------------------------------------------
EXCLUDED_PROJECT_FOLDERS = {"__template__"}
THUMBNAIL_EXTENSIONS = ["jpg", "png", "webp"]
THUMBNAIL_FILENAME = "thumbnail.jpg"
THUMBNAIL_MAX_EDGE = 1024

# ------------------------------------------------------------
# The generated index.html is derived from the live examples/__template__/
# index.html on disk (not a frozen copy) so it always tracks the actual
# dependency block, including future edits to it (added/removed libs, etc).
TEMPLATE_INDEX_PATH = os.path.join(PATH_EXAMPLES, "__template__", "index.html")
_PROJECT_MARKER = "<!-- PROJECT -->"


def _render_project_index_html(title: str, project_tags: str) -> str:
    with open(TEMPLATE_INDEX_PATH, "r", encoding="utf-8") as f:
        content = f.read()

    content, n_title = re.subn(
        r"(?s)<title>.*?</title>", lambda m: f"<title>{title}</title>", content, count=1
    )
    if n_title == 0:
        raise ValueError(f"could not locate <title> in {TEMPLATE_INDEX_PATH}")

    marker_pos = content.find(_PROJECT_MARKER)
    if marker_pos == -1:
        raise ValueError(f"could not locate '{_PROJECT_MARKER}' marker in {TEMPLATE_INDEX_PATH}")
    insert_at = marker_pos + len(_PROJECT_MARKER)

    if project_tags:
        content = content[:insert_at] + "\n" + project_tags + content[insert_at:]

    return content

# ------------------------------------------------------------
# Appended to the copied entry script (str.format() : braces doubled). The
# sketch's setup() / draw() were renamed setupOriginal() /
# drawOriginal() ; frontend/paramExplorer/importedSketch.js captures
# their createCanvas() and redirects their p5 calls to the tool's canvases.
BOILERPLATE_SUFFIX = """

// --- ParamExplorer scaffolding (auto-generated, review before use) ---
const USER_SKETCH_ID = '{sketch_id}';
let paramExplorer;

async function setup() {{
  noLoop();
  setupArtwork(true); // runs the sketch's setup() : its createCanvas() gives the canvas size
  noCanvas();

  paramExplorer = (new ParamExplorer(USER_SKETCH_ID)).setParameters({{
{parameters_block}
  }}){groups_block}.finalize();

  await paramExplorer.update();
  await createUI(paramExplorer, {{'viewCanvas' : ImportedSketch.viewCanvas()}});
}}

// Called for each new artwork, before the parameters values are set
function setupArtwork(newSeed=false) {{
  ImportedSketch.newArtwork(newSeed); // randomSeed() + noiseSeed()
  if (typeof setupOriginal === 'function') ImportedSketch.captureSetup(() => setupOriginal(newSeed));
  return globalThis;
}}

// Draws on the tool's canvas : p5 calls of the sketch go to `sketch`
async function drawArtwork(sketch) {{
  if (typeof drawOriginal === 'function') await ImportedSketch.draw(sketch, () => drawOriginal(sketch));
}}
{artwork_data_block}"""

# Saved with each image so the artwork can be drawn again (seed). Only
# generated when the sketch doesn't define them itself.
ARTWORK_DATA_BLOCK = """
function getArtworkData() {{ return ImportedSketch.getData(); }}
function setArtworkData(data) {{ ImportedSketch.setData(data); }}
"""

# p5 event handlers : renamed so p5 doesn't call them in the tool page
# (a mousePressed() calling redraw() would draw on the hidden global canvas)
P5_EVENT_HANDLERS = (
    "mousePressed", "mouseReleased", "mouseClicked", "doubleClicked", "mouseMoved", "mouseDragged",
    "mouseWheel", "keyPressed", "keyReleased", "keyTyped", "touchStarted", "touchMoved", "touchEnded",
    "windowResized", "deviceMoved", "deviceTurned", "deviceShaken",
)

# ------------------------------------------------------------
# When the source project isn't treated as a p5.js sketch to wrap, sketch.js
# is the untouched examples/__template__/sketch.js skeleton with its
# USER_SKETCH_ID swapped in. Read live from disk (not a frozen copy) so it
# always tracks the actual template file, including future edits to it.
TEMPLATE_SKETCH_PATH = os.path.join(PATH_EXAMPLES, "__template__", "sketch.js")
_USER_SKETCH_ID_RE = re.compile(r"(?m)^(const\s+USER_SKETCH_ID\s*=\s*)(['\"])(?:(?!\2).)*\2")


def _load_generic_sketch_template(sketch_id: str) -> str:
    with open(TEMPLATE_SKETCH_PATH, "r", encoding="utf-8") as f:
        content = f.read()

    content, n = _USER_SKETCH_ID_RE.subn(
        lambda m: f"{m.group(1)}{m.group(2)}{sketch_id}{m.group(2)}", content, count=1
    )
    if n == 0:
        raise ValueError(
            f"could not locate 'const USER_SKETCH_ID = ...' in {TEMPLATE_SKETCH_PATH}"
        )
    return content


# ------------------------------------------------------------
# Parameters code injection (from validated @explore rows)
_TEMPLATE_PARAMS_TODO_RE = re.compile(r"(?m)^[ \t]*// TODO : link your parameters here[ \t]*$")
_TEMPLATE_FINALIZE_RE = re.compile(r"\}\)\s*\.finalize\(\)\s*;")


def _groups_chain(group_lines, indent="  "):
    if not group_lines:
        return ""
    return f"\n{indent}.createGroups([\n" + "\n".join(group_lines) + f"\n{indent}])\n{indent}"


def _inject_parameters_into_template(content: str, entry_lines: list, group_lines) -> tuple:
    """Fills the generic __template__ sketch. Returns (content, ok)."""
    m = _TEMPLATE_PARAMS_TODO_RE.search(content)
    if not m:
        return content, False
    content = content[: m.start()] + "\n".join(entry_lines) + content[m.end():]
    if group_lines:
        m2 = _TEMPLATE_FINALIZE_RE.search(content, m.start())
        if not m2:
            return content, False
        content = content[: m2.start()] + "})" + _groups_chain(group_lines) + ".finalize();" + content[m2.end():]
    return content, True


# ------------------------------------------------------------
class _TitleScanner(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = None
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title = (self.title or "") + data


# ------------------------------------------------------------
class _ProjectHTMLScanner(HTMLParser):
    """Collects <title>, script/link/img references in document order (local
    ones, and remote script / stylesheet ones : CDN libraries), and whether
    <body> contains anything beyond <script> tags."""

    def __init__(self):
        super().__init__()
        self.title = None
        self.refs = []  # ordered list of {"tag": "script"/"link"/"img", "value": str, "remote": bool}
        self.body_has_extra_content = False
        self._in_title = False
        self._in_body = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag == "title":
            self._in_title = True
        elif tag == "body":
            self._in_body = True
            return
        elif tag in ("script", "img") and attrs.get("src"):
            self._maybe_record(tag, attrs["src"])
        elif tag == "link" and attrs.get("href") and "stylesheet" in (attrs.get("rel") or "stylesheet").lower():
            self._maybe_record(tag, attrs["href"])

        if self._in_body and tag != "script":
            self.body_has_extra_content = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "body":
            self._in_body = False

    def handle_data(self, data):
        if self._in_title:
            self.title = (self.title or "") + data
        elif self._in_body and data.strip():
            self.body_has_extra_content = True

    @property
    def local_refs(self):
        return [r for r in self.refs if not r["remote"]]

    def _maybe_record(self, tag, value):
        if value.startswith("data:"):
            return
        remote = value.startswith(("http://", "https://", "//"))
        if remote and tag == "img":
            return
        self.refs.append({"tag": tag, "value": value, "remote": remote})


# ------------------------------------------------------------
def sanitize_folder_name(raw: str) -> str:
    slug = re.sub(r"\s+", "-", (raw or "").strip().lower())
    slug = re.sub(r"[^a-z0-9_-]", "", slug)
    slug = re.sub(r"-{2,}", "-", slug).strip("-_.")
    if not slug or slug in EXCLUDED_PROJECT_FOLDERS or slug.startswith("."):
        raise ValueError(f"invalid project name: {raw!r}")
    return slug


# ------------------------------------------------------------
def extract_title_from_html(html_text: str) -> str | None:
    scanner = _TitleScanner()
    try:
        scanner.feed(html_text)
    except Exception:
        return None
    if scanner.title is None:
        return None
    title = scanner.title.strip()
    return title or None


# ------------------------------------------------------------
def find_project_thumbnail(project_dir: str) -> str | None:
    for ext in THUMBNAIL_EXTENSIONS:
        filename = f"thumbnail.{ext}"
        if os.path.isfile(os.path.join(project_dir, filename)):
            return filename
    return None


# ------------------------------------------------------------
def list_projects() -> list:
    projects = []

    if not os.path.isdir(PATH_EXAMPLES):
        return projects

    for name in sorted(os.listdir(PATH_EXAMPLES)):
        if name.startswith(".") or name in EXCLUDED_PROJECT_FOLDERS:
            continue

        project_dir = os.path.join(PATH_EXAMPLES, name)
        if not os.path.isdir(project_dir):
            continue

        index_path = os.path.join(project_dir, "index.html")
        if not os.path.isfile(index_path):
            continue

        try:
            with open(index_path, "r", encoding="utf-8") as f:
                html_text = f.read()
        except Exception:
            html_text = ""

        title = extract_title_from_html(html_text) or name

        thumbnail_filename = find_project_thumbnail(project_dir)
        thumbnail_url = (
            f"/{PATH_EXAMPLES}/{name}/{thumbnail_filename}"
            if thumbnail_filename
            else None
        )

        projects.append(
            {
                "name": name,
                "title": title,
                "url": f"/{PATH_EXAMPLES}/{name}/",
                "thumbnail_url": thumbnail_url,
            }
        )

    return projects


# ------------------------------------------------------------
def save_project_thumbnail(name: str, b64_data: str) -> dict:
    folder_name = sanitize_folder_name(name)
    project_dir = os.path.join(PATH_EXAMPLES, folder_name)

    if not os.path.isdir(project_dir):
        raise ValueError(f"project '{folder_name}' does not exist")

    if not b64_data:
        raise ValueError("'image_data' is empty")

    # Strip a possible data URL prefix (e.g. "data:image/png;base64,...")
    if "," in b64_data and b64_data.strip().startswith("data:"):
        b64_data = b64_data.split(",", 1)[1]

    try:
        image_bytes = base64.b64decode(b64_data)
        image = Image.open(BytesIO(image_bytes))
        image = image.convert("RGB")
    except Exception as e:
        raise ValueError(f"invalid image data: {e}")

    if max(image.width, image.height) > THUMBNAIL_MAX_EDGE:
        ratio = THUMBNAIL_MAX_EDGE / max(image.width, image.height)
        new_size = (int(image.width * ratio), int(image.height * ratio))
        image = image.resize(new_size, Image.LANCZOS)

    filepath = os.path.join(project_dir, THUMBNAIL_FILENAME)
    image.save(filepath, "JPEG", quality=85)

    return {
        "name": folder_name,
        "thumbnail_url": f"/{PATH_EXAMPLES}/{folder_name}/{THUMBNAIL_FILENAME}?t={int(time.time())}",
    }


# ------------------------------------------------------------
_INDEX_FILE_RE = re.compile(r"(?i)^index.*\.html$")


# ------------------------------------------------------------
def list_index_candidates(source_path: str) -> list:
    if not source_path or not os.path.isabs(source_path) or not os.path.isdir(source_path):
        raise ValueError(f"source path does not exist or is not absolute: {source_path!r}")

    candidates = []
    for name in os.listdir(source_path):
        if os.path.isfile(os.path.join(source_path, name)) and _INDEX_FILE_RE.match(name):
            candidates.append(name)

    # "index.html" first (if present), then alphabetically
    candidates.sort(key=lambda n: (n.lower() != "index.html", n.lower()))
    return candidates


# ------------------------------------------------------------
# A local ref is only ever excluded from the plain-asset copy when its
# content actually looks like a p5.js sketch entry (defines both top-level
# setup() and draw()) — not merely because its filename starts with
# "sketch" (e.g. a shared "sketch-common.js" full of helpers must still be
# copied). Matching content means it would duplicate/conflict with the
# tool's own generated sketch.js, so it's dropped instead of copied.
_SETUP_FUNC_RE = re.compile(r"(?m)^\s*(?:async\s+)?function\s+setup\s*\(")
_DRAW_FUNC_RE = re.compile(r"(?m)^\s*(?:async\s+)?function\s+draw\s*\(")


def _looks_like_sketch_entry(file_abs_path: str) -> bool:
    try:
        with open(file_abs_path, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return False
    return bool(_SETUP_FUNC_RE.search(content) and _DRAW_FUNC_RE.search(content))


# Matches an existing top-level USER_SKETCH_ID declaration in a copied
# entry script, so it can be stripped before the tool declares its own
# (avoids a duplicate const/let/var redeclaration, a JS SyntaxError).
_USER_SKETCH_ID_DECL_RE = re.compile(
    r"(?m)^[ \t]*(?:const|let|var)\s+USER_SKETCH_ID\s*=.*?;[ \t]*\n?"
)


# ------------------------------------------------------------
# p5.js itself (p5.js / p5.min.js, any version) : the generated index.html
# already loads the tool's own copy, a second one would start a second
# global p5 instance. Add-ons (p5.sound.js, ...) are kept.
_P5_LIB_RE = re.compile(r"^p5(?:\.min)?\.js$", re.IGNORECASE)


def _is_p5_lib(ref_value: str) -> bool:
    return bool(_P5_LIB_RE.match(os.path.basename(ref_value.split("?")[0])))


# ------------------------------------------------------------
def _strip_leading_dotdot(rel_path: str) -> str:
    parts = re.split(r"[\\/]+", rel_path)
    while parts and parts[0] in ("..", "."):
        parts.pop(0)
    return "/".join(parts)


# ------------------------------------------------------------
def _render_project_tag(tag: str, dest_rel: str) -> str | None:
    if tag == "script":
        return f'    <script src="{dest_rel}"></script>'
    if tag == "link":
        return f'    <link href="{dest_rel}" rel="stylesheet" type="text/css">'
    return None


# ------------------------------------------------------------
def _analyze_source(source_path: str, index_filename: str, p5js_project: bool) -> dict:
    """Shared by scan_project() and import_project() : reads the source
    index file and decides which local refs are copied and which script is
    the entry point (p5js mode). Raises ValueError on invalid input."""
    if not source_path or not os.path.isabs(source_path) or not os.path.isdir(source_path):
        raise ValueError(f"source path does not exist or is not absolute: {source_path!r}")

    # index_filename must be a bare filename matching index*.html — no path
    # separators, so it can't be used to read files outside source_path.
    if not index_filename or os.path.basename(index_filename) != index_filename:
        raise ValueError(f"invalid index file name: {index_filename!r}")
    if not _INDEX_FILE_RE.match(index_filename):
        raise ValueError(f"index file name must match 'index*.html': {index_filename!r}")

    source_index_path = os.path.join(source_path, index_filename)
    if not os.path.isfile(source_index_path):
        raise ValueError(f"file not found in source folder: {index_filename!r}")

    with open(source_index_path, "r", encoding="utf-8") as f:
        source_html = f.read()

    scanner = _ProjectHTMLScanner()
    scanner.feed(source_html)

    # In p5js mode, the last local <script> tag is treated as the entry
    # point and is transformed into sketch.js (not copied as a plain
    # reference). In generic mode there's no such special-casing: every
    # local ref is just copied and re-referenced as-is, and sketch.js is
    # always the untouched __template__ skeleton.
    entry_ref = None
    other_refs = scanner.refs

    if p5js_project:
        entry_index = None
        for i in range(len(scanner.refs) - 1, -1, -1):
            if scanner.refs[i]["tag"] == "script" and not scanner.refs[i]["remote"]:
                entry_index = i
                break
        if entry_index is None:
            raise ValueError(
                "no local <script> tag found in source index.html; cannot determine entry point"
            )
        entry_ref = scanner.refs[entry_index]
        other_refs = [ref for i, ref in enumerate(scanner.refs) if i != entry_index]

    skipped_libs = [ref["value"] for ref in other_refs if ref["tag"] == "script" and _is_p5_lib(ref["value"])]
    other_refs = [ref for ref in other_refs if not (ref["tag"] == "script" and _is_p5_lib(ref["value"]))]

    return {"scanner": scanner, "entry_ref": entry_ref, "other_refs": other_refs, "skipped_libs": skipped_libs}


def _scripts_to_scan(source_path: str, analysis: dict) -> list:
    """(ref value, absolute path) of every script that ends up in the
    imported project, i.e. that may hold @explore annotations."""
    out = []
    for ref in analysis["other_refs"]:
        if ref["tag"] != "script" or ref["remote"]:
            continue
        source_abs = os.path.normpath(os.path.join(source_path, ref["value"]))
        if not os.path.isfile(source_abs) or _looks_like_sketch_entry(source_abs):
            continue
        out.append((ref["value"], source_abs))
    entry_ref = analysis["entry_ref"]
    if entry_ref:
        source_abs = os.path.normpath(os.path.join(source_path, entry_ref["value"]))
        if os.path.isfile(source_abs):
            out.append((entry_ref["value"], source_abs))
    return out


def _read_files(files: list, errors: list) -> list:
    texts = []
    for value, source_abs in files:
        try:
            with open(source_abs, "r", encoding="utf-8") as f:
                texts.append((value, f.read()))
        except Exception as e:
            errors.append(f"could not read {value}: {e}")
    return texts


def _scan_files(files: list) -> tuple:
    rows, candidates, errors = [], [], []
    texts = _read_files(files, errors)
    for value, text in texts:
        r, c = scan_source(text, value)
        rows.extend(r)
        candidates.extend(c)

    # Explored global variables assigned in a function (e.g. draw() drawing
    # its own random values) : listed so they can be neutralized, and their
    # random(a, b) gives a range
    names = {r["prop"] for r in rows + candidates if r.get("path") == "" and r.get("prop")}
    assignments = []
    for value, text in texts:
        assignments.extend(find_assignments(text, value, names))
    apply_random_hints(rows + candidates, assignments)
    for a in assignments:
        # draw() runs after the tool has set the values : overwriting them
        # there defeats the exploration. setup() runs before, harmless.
        a["neutralize"] = a["single"] and a["func"] == "draw"
    return rows, candidates, assignments, errors


# ------------------------------------------------------------
_DOM_CREATE_RE = re.compile(
    r"\b(createSlider|createButton|createInput|createSelect|createCheckbox|createRadio|createDiv|"
    r"createP|createSpan|createImg|createA|createElement|createFileInput|createColorPicker|"
    r"createVideo|createCapture|createAudio)\s*\("
)
_CREATE_CANVAS_RE = re.compile(r"\bcreateCanvas\s*\(([^;]*)\)")


def _sketch_notes(text: str, file: str) -> list:
    """What the tool can't adapt on its own in a p5.js entry script."""
    notes = []
    funcs = function_code(text)
    setup = funcs.get("setup", "")
    draw = funcs.get("draw", "")

    m = _CREATE_CANVAS_RE.search(setup)
    if m and "WEBGL" in m.group(1):
        notes.append(f"{file} : createCanvas(..., WEBGL) — the tool draws on 2D canvases")
    if m and re.search(r"\bwindow(Width|Height)\b", m.group(1)):
        notes.append(f"{file} : the canvas size depends on the window (windowWidth / windowHeight) — "
                     f"the size at import time will be used")
    dom = sorted(set(_DOM_CREATE_RE.findall(setup)))
    if dom:
        notes.append(f"{file} : setup() creates DOM elements ({', '.join(dom)}) — setup() runs again "
                     f"for each new artwork, they would be created several times")
    if re.search(r"\b(frameCount|millis|deltaTime)\b", draw):
        notes.append(f"{file} : draw() uses frameCount / millis() — the tool draws one still frame per artwork")
    handlers = [h for h in P5_EVENT_HANDLERS if h in funcs]
    if handlers:
        notes.append(f"{file} : {', '.join(h + '()' for h in handlers)} renamed with an 'Original' suffix — "
                     f"not called in the tool")
    return notes


# ------------------------------------------------------------
def scan_project(source_path: str, index_filename: str = "index.html", p5js_project: bool = True) -> dict:
    """Read-only pass : returns the parameters found through @explore
    annotations (rows), plus non-annotated candidates, for the import UI."""
    analysis = _analyze_source(source_path, index_filename, p5js_project)
    files = _scripts_to_scan(source_path, analysis)
    rows, candidates, assignments, errors = _scan_files(files)

    for row, issues in zip(rows, validate_rows(rows)):
        row["issues"] = issues

    notes = []
    if p5js_project and analysis["entry_ref"]:
        entry = analysis["entry_ref"]["value"]
        for value, text in _read_files([f for f in files if f[0] == entry], errors):
            notes.extend(_sketch_notes(text, value))

    return {
        "title": (analysis["scanner"].title or "").strip(),
        "files_scanned": [value for value, _ in files],
        "parameters": rows,
        "candidates": candidates,
        "overrides": assignments,
        "warnings": errors + notes,
    }


# ------------------------------------------------------------
_ROW_FIELDS = ("enabled", "key", "prop", "path", "inferred_path", "type", "range", "choices",
               "labels", "labels_range", "label", "group", "file", "line", "decl_line",
               "annotated", "decl", "suggested", "detached")


def _sanitize_rows(parameters) -> list:
    if not isinstance(parameters, list):
        raise ValueError("'parameters' must be a list")
    rows = []
    for p in parameters:
        if not isinstance(p, dict):
            raise ValueError("invalid parameter entry")
        row = {k: p.get(k) for k in _ROW_FIELDS}
        row["enabled"] = bool(row["enabled"])
        row["annotated"] = bool(row["annotated"])
        row["detached"] = bool(row["detached"])
        for k in ("key", "prop", "type", "choices", "labels", "labels_range", "label", "group", "file", "decl"):
            if row[k] is not None and not isinstance(row[k], str):
                row[k] = str(row[k])
        for k in ("path", "inferred_path"):
            if row[k] is not None:
                row[k] = str(row[k]).strip()
        rng = row["range"]
        row["range"] = [str(x) for x in rng][:2] if isinstance(rng, list) and len(rng) == 2 else ["", ""]
        for k in ("line", "decl_line"):
            try:
                row[k] = int(row[k]) if row[k] is not None else None
            except (TypeError, ValueError):
                row[k] = None
        rows.append(row)
    return rows


def _check_rows(rows: list) -> list:
    """Raises ValueError if an enabled row has a blocking issue, returns the
    enabled rows otherwise."""
    problems = []
    for row, issues in zip(rows, validate_rows(rows)):
        errs = [msg for lvl, msg in issues if lvl == "error"]
        if row["enabled"] and errs:
            problems.append(f"{row.get('key') or row.get('prop') or '?'}: {', '.join(errs)}")
    if problems:
        raise ValueError("invalid parameters — " + "; ".join(problems))
    return [r for r in rows if r["enabled"]]


def _apply_annotation_edits(text: str, file_value: str, rows: list, warnings: list) -> str:
    """Rewrites the @explore comments of `file_value` so they reflect the
    validated rows : only annotations whose meaning changed are rewritten,
    and non-annotated variables the user added get a new annotation."""
    file_rows = [r for r in rows if r.get("file") == file_value and r.get("line")]
    if not file_rows:
        return text

    original = {r["line"]: r for r in scan_source(text, file_value)[0]}
    to_edit = []
    for r in file_rows:
        if r["annotated"]:
            o = original.get(r["line"])
            if o is None:
                warnings.append(f"{file_value}:{r['line']} annotation not found anymore, not rewritten")
                continue
            # unchanged and complete in the source : keep the user's formatting
            if render_annotation(o) == render_annotation(r) and not r.get("suggested"):
                continue
        to_edit.append(r)

    if not to_edit:
        return text
    text, _, w = rewrite_annotations(text, to_edit)
    warnings.extend(w)
    return text


def _neutralize_assignments(text: str, file_value: str, rows: list, neutralize, warnings: list) -> str:
    """Comments out the lines assigning an explored global variable in a
    function. `neutralize` : "file:line" ids chosen in the import dialog, or
    None for the default choice (single assignments in draw(), as the scan
    proposes them)."""
    names = {r["prop"] for r in rows if (r.get("path") or "") == "" and r.get("prop")}
    if not names:
        return text
    found = {a["id"]: a for a in find_assignments(text, file_value, names)}
    if neutralize is None:
        neutralize = {id_ for id_, a in found.items() if a["single"] and a["func"] == "draw"}
    lines = []
    for id_ in sorted(neutralize):
        if not id_.startswith(file_value + ":"):
            continue
        a = found.get(id_)
        if a is None or not a["single"]:
            warnings.append(f"{id_} : line not commented out (not a single assignment of an explored variable)")
            continue
        lines.append(a["line"])
    if lines:
        warnings.append(
            f"{file_value} : {len(lines)} line(s) assigning explored variables commented out "
            f"(marked '// [ParamExplorer]')"
        )
    return neutralize_lines(text, lines)


def _rename_function(text: str, name: str, new_name: str) -> tuple:
    return re.subn(rf"(?m)^(\s*)(async\s+)?function\s+{name}\s*\(", rf"\1\2function {new_name}(", text, count=1)


# ------------------------------------------------------------
def import_project(
    folder_name: str,
    source_path: str,
    index_filename: str = "index.html",
    p5js_project: bool = True,
    parameters=None,
    neutralize=None,
) -> dict:
    folder_name = sanitize_folder_name(folder_name)

    examples_root = os.path.abspath(PATH_EXAMPLES)
    dest_dir = os.path.abspath(os.path.join(examples_root, folder_name))
    if not dest_dir.startswith(examples_root + os.sep):
        raise ValueError("resolved destination escapes examples/ directory")
    if os.path.exists(dest_dir):
        raise ValueError(f"a project named '{folder_name}' already exists")

    analysis = _analyze_source(source_path, index_filename, p5js_project)
    scanner = analysis["scanner"]
    entry_ref = analysis["entry_ref"]
    other_refs = analysis["other_refs"]

    # Validated parameters (from the import table). None = legacy call,
    # nothing generated (setParameters left with a TODO).
    params_rows = None
    enabled_rows = []
    if not p5js_project:
        # shell around the empty template : parameters are written by hand
        parameters, neutralize = None, []
    if parameters is not None:
        params_rows = _sanitize_rows(parameters)
        enabled_rows = _check_rows(params_rows)

    # "file:line" ids of the lines assigning explored variables to comment
    # out ; None (not given) = the default choice, made per file
    if neutralize is not None:
        if not isinstance(neutralize, list):
            raise ValueError("'neutralize' must be a list")
        neutralize = {str(x) for x in neutralize}

    title = (scanner.title or "").strip() or folder_name.replace("-", " ").replace("_", " ").title()

    warnings = [
        f"'{v}' not copied — p5.js is already loaded by ParamExplorer" for v in analysis["skipped_libs"]
    ]
    files_copied = []
    files_kept_remote = []
    project_tag_lines = []
    n_setup = 0
    n_draw = 0
    entry_value = None
    params_injected = False
    annotation_rows = [r for r in (params_rows or []) if r["enabled"]]

    entry_lines = render_parameter_entries(enabled_rows) if enabled_rows else []
    group_lines = render_groups(enabled_rows) if enabled_rows else None

    os.makedirs(dest_dir)

    try:
        for ref in other_refs:
            value = ref["value"]
            if ref["remote"]:
                # CDN library / stylesheet : kept as is (p5.js itself was skipped)
                project_tag_lines.append(_render_project_tag(ref["tag"], value))
                files_kept_remote.append(value)
                continue
            dest_rel = _strip_leading_dotdot(value)
            source_abs = os.path.normpath(os.path.join(source_path, value))
            dest_abs = os.path.join(dest_dir, dest_rel)

            if not os.path.isfile(source_abs):
                warnings.append(f"referenced file not found: {value} (skipped)")
                continue

            if _looks_like_sketch_entry(source_abs):
                warnings.append(
                    f"'{value}' not copied — it defines setup()/draw() and would duplicate/conflict "
                    f"with the tool's generated sketch.js"
                )
                continue

            os.makedirs(os.path.dirname(dest_abs), exist_ok=True)
            if ref["tag"] == "script" and (
                any(r.get("file") == value for r in annotation_rows)
                or neutralize is None
                or any(n.startswith(value + ":") for n in neutralize)
            ):
                with open(source_abs, "r", encoding="utf-8") as f:
                    text = f.read()
                # line count kept : annotation rows still reference the right lines
                text = _neutralize_assignments(text, value, enabled_rows, neutralize, warnings)
                text = _apply_annotation_edits(text, value, annotation_rows, warnings)
                with open(dest_abs, "w", encoding="utf-8") as f:
                    f.write(text)
            else:
                shutil.copy2(source_abs, dest_abs)
            files_copied.append({"source": value, "dest": dest_rel})

            tag_line = _render_project_tag(ref["tag"], dest_rel)
            if tag_line is not None:
                project_tag_lines.append(tag_line)
                if ref["tag"] == "link":
                    warnings.append(
                        f"stylesheet '{value}' is loaded in the tool page : its rules also apply "
                        f"to the ParamExplorer interface"
                    )
            elif ref["tag"] == "img":
                warnings.append(
                    f"image '{value}' copied but its <img> tag was not migrated "
                    f"(the generated index.html body only contains sketch.js)"
                )

        if p5js_project:
            # Entry script -> always written as sketch.js
            entry_value = entry_ref["value"]
            entry_source_abs = os.path.normpath(os.path.join(source_path, entry_value))
            if not os.path.isfile(entry_source_abs):
                raise ValueError(f"entry script not found on disk: {entry_value!r}")

            with open(entry_source_abs, "r", encoding="utf-8") as f:
                sketch_content = f.read()

            # Annotations first : rows reference the original line numbers
            # (neutralizing keeps the line count)
            sketch_content = _neutralize_assignments(sketch_content, entry_value, enabled_rows, neutralize, warnings)
            sketch_content = _apply_annotation_edits(sketch_content, entry_value, annotation_rows, warnings)

            # Strip any pre-existing USER_SKETCH_ID declaration (e.g. the
            # source was itself already a ParamExplorer sketch) so the
            # fresh one appended below — using the name given at project
            # creation — doesn't collide with it (duplicate const/let/var
            # declarations are a JS SyntaxError).
            sketch_content = _USER_SKETCH_ID_DECL_RE.sub("", sketch_content)

            sketch_content, n_setup = _rename_function(sketch_content, "setup", "setupOriginal")
            sketch_content, n_draw = _rename_function(sketch_content, "draw", "drawOriginal")
            # A plain p5 sketch has neither : the generated ones replace them
            for own in ("setupArtwork", "drawArtwork"):
                if re.search(rf"(?m)^\s*(?:async\s+)?function\s+{own}\s*\(", sketch_content):
                    warnings.append(
                        f"{entry_value} : {own}() is already defined — the generated {own}() "
                        f"comes after it and replaces it (import with p5.js unchecked to keep yours)"
                    )
            for handler in P5_EVENT_HANDLERS:
                sketch_content, _ = _rename_function(sketch_content, handler, handler + "Original")

            # getArtworkData() / setArtworkData() : the sketch's own, else the seed
            defines_data = all(
                re.search(rf"(?m)^\s*(?:async\s+)?function\s+{f}\s*\(", sketch_content)
                for f in ("getArtworkData", "setArtworkData")
            )
            sketch_content += BOILERPLATE_SUFFIX.format(
                sketch_id=folder_name,
                parameters_block="\n".join(entry_lines) if entry_lines else "    // TODO: bind your parameters here",
                groups_block=_groups_chain(group_lines),
                artwork_data_block="" if defines_data else ARTWORK_DATA_BLOCK.format(),
            )
            params_injected = bool(entry_lines)
        else:
            sketch_content = _load_generic_sketch_template(folder_name)
            if entry_lines:
                sketch_content, params_injected = _inject_parameters_into_template(
                    sketch_content, entry_lines, group_lines
                )
                if not params_injected:
                    warnings.append(
                        "could not locate the parameters block in examples/__template__/sketch.js — "
                        "parameters were not generated"
                    )

        with open(os.path.join(dest_dir, "sketch.js"), "w", encoding="utf-8") as f:
            f.write(sketch_content)

        if scanner.body_has_extra_content:
            warnings.append(
                "the source index.html <body> contained markup beyond <script> tags "
                "(e.g. custom DOM/canvas containers) — this was not migrated"
            )

        project_tags = "\n".join(project_tag_lines)
        new_index_html = _render_project_index_html(title, project_tags)
        with open(os.path.join(dest_dir, "index.html"), "w", encoding="utf-8") as f:
            f.write(new_index_html)

    except Exception:
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise

    todos = []
    if params_injected:
        todos.append(f"Check the {len(enabled_rows)} generated parameters in paramExplorer.setParameters({{...}}) in sketch.js")
    else:
        todos.append("Bind your parameters in paramExplorer.setParameters({...}) in sketch.js")
    if p5js_project:
        todos.append("Check that the artwork draws as in the original sketch (setup() now runs for each new "
                     "artwork, before the parameters values are set)")
        if n_setup == 0:
            todos.append(
                "No top-level 'function setup(' found in the source script — check the initialization manually"
            )
        if n_draw == 0:
            todos.append(
                "No top-level 'function draw(' found in the source script — check the rendering manually"
            )
    else:
        todos.append("Write setupArtwork() and drawArtwork(sketch) in sketch.js (it starts from the empty template), "
                     "using the copied scripts")

    return {
        "folder_name": folder_name,
        "title": title,
        "url": f"/{PATH_EXAMPLES}/{folder_name}/",
        "source_index_file": index_filename,
        "p5js_project": p5js_project,
        "files_copied": files_copied,
        "files_kept_remote": files_kept_remote,
        "entry_script": {"source": entry_value, "dest": "sketch.js"} if p5js_project else None,
        "parameters": [
            {
                "key": r["key"],
                "path": r.get("path") or "",
                "type": r["type"],
                "range": r["range"] if r["type"] != "choice" else None,
                "choices": r["choices"] if r["type"] == "choice" else None,
            }
            for r in enabled_rows
        ] if params_injected else [],
        "warnings": warnings,
        "todos": todos,
    }


# ------------------------------------------------------------
def trash_project(name: str) -> dict:
    """Moves a project folder to backend/data/trash/ instead of deleting it
    outright. Permanent removal is a separate, manual step (emptying that
    trash folder), not performed by this function."""
    folder_name = sanitize_folder_name(name)
    project_dir = os.path.join(PATH_EXAMPLES, folder_name)

    if not os.path.isdir(project_dir):
        raise ValueError(f"project '{folder_name}' does not exist")

    os.makedirs(PATH_TRASH, exist_ok=True)

    timestamp = time.strftime("%Y%m%d-%H%M%S")
    trashed_name = f"{folder_name}__{timestamp}"
    trash_dir = os.path.join(PATH_TRASH, trashed_name)

    shutil.move(project_dir, trash_dir)

    return {"name": folder_name, "trashed_as": trashed_name}
