"""
@explore annotations : discovering ParamExplorer parameters from comments
in the source code of an imported project.

Syntax (single-line '//' comments only) :

    var LAYERS = 12;              // @explore 1..40
    // @explore float 0..PI/2 label="Angle" group="Subdivision"
    let angleAmp = 0.3;
    var mode = 0;                 // @explore choice [0,1,2] labels=["Grid","Voronoi","Radial"]
    var style = 0;                // @explore choice Grid|Voronoi|Radial
    // @explore N1 float 0.001..20          (detached form, explicit target)
    // @explore scene.hyper.nbSquares integer 2..30

    // @explore-path scene.hyper           (applies to the next class :
    class Hyper {                           its this.x annotations resolve
      constructor() {                       against 'scene.hyper')
        this.nbSquares = 8;       // @explore 2..30
      }
    }

Options : path=<js path>, name=<parameter key>, label="..", group="..",
labels=[..], labels-range=[..], choices=[..], range=[min,max].

An annotation alone on its line applies to the next code line. An
annotation after code applies to that line.

Every detected parameter becomes a "row" (a plain dict, JSON friendly)
that the import UI shows in a table so the user can complete / fix it.
validate_rows() is the authoritative check run again at import time.
"""

import json
import math
import re

# ------------------------------------------------------------
TYPES = ("float", "integer", "choice")
TYPE_ALIASES = {"float": "float", "integer": "integer", "int": "integer", "choice": "choice", "bool": "choice", "boolean": "choice"}

IDENT = r"[A-Za-z_$][\w$]*"
_IDENT_RE = re.compile(rf"^{IDENT}$")
_PATH_RE = re.compile(rf"^{IDENT}(?:\.{IDENT})*$")
# JS expressions allowed as range bounds (numbers, constants like PI, arithmetic)
_BOUND_EXPR_RE = re.compile(r"^[\w$.+\-*/%() ]+$")
_NUMBER_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")

_ANNOTATION_RE = re.compile(r"//\s*@explore(?P<kind>-path)?(?![\w-])(?P<body>.*)$")
_TOKEN_RE = re.compile(
    r"""\s*(?:
        (?P<key>[A-Za-z][\w-]*)=(?P<val>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\[[^\]]*\]|\S+)
      | (?P<bracket>\[[^\]]*\])
      | (?P<word>\S+)
    )""",
    re.X,
)

MAX_CANDIDATES = 300


# ------------------------------------------------------------
def _is_number(s):
    return isinstance(s, str) and bool(_NUMBER_RE.match(s.strip()))


def _is_int_literal(s):
    return _is_number(s) and re.match(r"^[+-]?\d+$", s.strip()) is not None


def _num(s):
    return float(s.strip())


def _fmt_num(v):
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, float):
        return repr(round(v, 6))
    return str(v)


def _unquote(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        try:
            if s[0] == '"':
                return json.loads(s)
        except Exception:
            pass
        return s[1:-1]
    return s


def _split_list(s):
    """'[a, "b", 3]' -> ['a', 'b', '3'] (items as strings, quotes removed)."""
    inner = s.strip()
    if inner.startswith("["):
        inner = inner[1:]
    if inner.endswith("]"):
        inner = inner[:-1]
    items = re.findall(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|[^,]+', inner)
    return [_unquote(i) for i in (x.strip() for x in items) if i != ""]


# ------------------------------------------------------------
# Source scanning : strips strings / comments to track braces, and gives for
# each line the stack of enclosing '{' owners at the start of the line.
# ------------------------------------------------------------
_OWNER_CLASS_RE = re.compile(rf"\bclass\s+({IDENT})")
_OWNER_FUNC_RE = re.compile(rf"\bfunction\s*\*?\s*({IDENT})?\s*\([^()]*\)\s*$")
_OWNER_ARROW_RE = re.compile(rf"(?:^|[;{{\s])(?:var|let|const)\s+({IDENT})\s*=\s*(?:async\s+)?(?:\([^()]*\)|{IDENT})\s*=>\s*$")
_OWNER_METHOD_RE = re.compile(rf"^\s*(?:static\s+)?(?:async\s+)?({IDENT})\s*\([^()]*\)\s*$")
_OWNER_DECL_RE = re.compile(rf"(?:^|[;{{\s])(var|let|const)\s+({IDENT})\s*=\s*$")
_OWNER_PROP_RE = re.compile(rf"(?:^|[,{{\s])({IDENT})\s*:\s*$")
_OWNER_ASSIGN_RE = re.compile(rf"(?:^|[;{{\s])({IDENT}(?:\.{IDENT})*)\s*=\s*$")


def _owner_for(prefix):
    prefix = prefix.rstrip()
    m = _OWNER_CLASS_RE.search(prefix)
    if m:
        return {"kind": "class", "name": m.group(1)}
    m = _OWNER_FUNC_RE.search(prefix) or _OWNER_ARROW_RE.search(prefix)
    if m:
        return {"kind": "function", "name": m.group(1) or ""}
    m = _OWNER_METHOD_RE.search(prefix)
    if m and m.group(1) not in ("if", "for", "while", "switch", "catch", "with", "function"):
        return {"kind": "function", "name": m.group(1), "method": True}
    m = _OWNER_DECL_RE.search(prefix)
    if m:
        return {"kind": "object", "name": m.group(2), "decl": m.group(1)}
    m = _OWNER_PROP_RE.search(prefix)
    if m:
        return {"kind": "prop", "name": m.group(1)}
    m = _OWNER_ASSIGN_RE.search(prefix)
    if m:
        return {"kind": "object", "name": m.group(1), "decl": "assign"}
    return {"kind": "block"}


def _scan_structure(lines):
    """Returns (code_lines, stacks) : code_lines[i] is line i with strings
    and comments blanked, stacks[i] the brace-owner stack at its start."""
    code_lines = []
    stacks = []
    stack = []
    in_block_comment = False
    in_template = False
    prev_code = ""  # last non-blank code line, for '{' alone on its line

    for line in lines:
        stacks.append(list(stack))
        out = []
        i = 0
        n = len(line)
        while i < n:
            c = line[i]
            if in_block_comment:
                if line.startswith("*/", i):
                    in_block_comment = False
                    i += 2
                else:
                    i += 1
                out.append(" ")
                continue
            if in_template:
                if c == "\\":
                    i += 2
                    out.append("  ")
                    continue
                if c == "`":
                    in_template = False
                out.append(" ")
                i += 1
                continue
            if line.startswith("//", i):
                break
            if line.startswith("/*", i):
                in_block_comment = True
                i += 2
                out.append("  ")
                continue
            if c in "\"'":
                j = i + 1
                while j < n and line[j] != c:
                    j += 2 if line[j] == "\\" else 1
                out.append('""')
                i = j + 1
                continue
            if c == "`":
                in_template = True
                out.append(" ")
                i += 1
                continue
            if c == "{":
                prefix = "".join(out)
                stack.append(_owner_for(prefix if prefix.strip() else prev_code))
            elif c == "}":
                if stack:
                    stack.pop()
            out.append(c)
            i += 1
        code_lines.append("".join(out))
        if code_lines[-1].strip():
            prev_code = code_lines[-1]

    return code_lines, stacks


def _object_path(stack):
    """Path of the object literal enclosing a property line, if the whole
    chain is a top-level object literal (e.g. params.colors)."""
    if not stack:
        return None
    root = stack[0]
    if root["kind"] != "object":
        return None
    if root.get("decl") == "assign" and "." in root["name"]:
        return None
    parts = [root["name"]]
    for entry in stack[1:]:
        if entry["kind"] != "prop":
            return None
        parts.append(entry["name"])
    return ".".join(parts)


def _enclosing_class(stack):
    for entry in reversed(stack):
        if entry["kind"] == "class":
            return entry
    return None


# ------------------------------------------------------------
# Declarations
# ------------------------------------------------------------
_DECL_HEAD_RE = re.compile(r"^\s*(?:export\s+)?(var|let|const)\s+(.*?)\s*;?\s*$")
_DECLARATOR_RE = re.compile(rf"^\s*({IDENT})\s*(?:=(?!=)\s*(.*?))?\s*$", re.S)
_THIS_RE = re.compile(rf"^\s*this\.({IDENT})\s*=\s*(.*?)\s*;?\s*$")
_PROP_RE = re.compile(rf"^\s*({IDENT})\s*:\s*(.*?)\s*,?\s*$")
_ASSIGN_RE = re.compile(rf"^\s*({IDENT}(?:\.{IDENT})*)\s*=\s*(?!=)(.*?)\s*;?\s*$")


def _parse_literal(expr):
    """Returns ('int'|'float'|'bool'|None, python value)"""
    if expr is None:
        return None, None
    e = expr.strip().rstrip(";,").strip()
    if _is_int_literal(e):
        return "int", int(e)
    if _is_number(e):
        return "float", float(e)
    if e in ("true", "false"):
        return "bool", e == "true"
    return None, None


def _split_top_level(text, sep=","):
    """Splits on `sep` outside brackets and strings."""
    parts, depth, cur, quote = [], 0, [], None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            cur.append(c)
            if c == "\\" and i + 1 < len(text):
                cur.append(text[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'`":
            quote = c
            cur.append(c)
        elif c in "([{":
            depth += 1
            cur.append(c)
        elif c in ")]}":
            depth -= 1
            cur.append(c)
        elif c == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    return parts


def _var_declarations(code, stack):
    """'var a = 1, b = 2;' -> one dict per declared variable, or None when
    the line is not a (simple) var/let/const declaration."""
    m = _DECL_HEAD_RE.match(code)
    if not m:
        return None
    decl = m.group(1)
    parts = _split_top_level(m.group(2))
    if parts and not parts[-1].strip():
        parts.pop()  # 'var a = 1,' continued on the next line
    out = []
    for part in parts:
        mm = _DECLARATOR_RE.match(part)
        if not mm:
            return None  # destructuring or something we don't understand
        name, init = mm.group(1), mm.group(2)
        if len(stack) == 0:
            out.append({"prop": name, "path": "", "decl": decl, "init": init, "scope": "global"})
        else:
            out.append({"prop": name, "path": None, "decl": decl, "init": init, "scope": "local"})
    if not out:
        return None
    if len(out) > 1:
        names = [d["prop"] for d in out]
        for d in out:
            d["multi"] = names
    return out


def _describe_declaration(code, stack, class_paths):
    """Identifies what a code line declares. Returns a dict with prop,
    path (None when unknown), inferred_path, decl, init (raw expr) or None.
    For a multiple declaration, describes its first variable ('multi' lists
    all of them) : see _describe_declarations()."""
    decls = _describe_declarations(code, stack, class_paths)
    return decls[0] if decls else None


def _describe_declarations(code, stack, class_paths):
    decls = _var_declarations(code, stack)
    if decls:
        return decls
    d = _describe_other(code, stack, class_paths)
    return [d] if d else None


def _describe_other(code, stack, class_paths):

    m = _THIS_RE.match(code)
    if m:
        cls = _enclosing_class(stack)
        path = class_paths.get(cls["name"]) if cls else None
        return {"prop": m.group(1), "path": path, "decl": "this", "init": m.group(2),
                "scope": "member", "class": cls["name"] if cls else None}

    if stack and stack[-1]["kind"] in ("object", "prop"):
        m = _PROP_RE.match(code)
        if m:
            path = _object_path(stack)
            return {"prop": m.group(1), "path": path, "decl": "prop", "init": m.group(2), "scope": "object"}

    m = _ASSIGN_RE.match(code)
    if m:
        target = m.group(1)
        if target.startswith("this."):
            return None
        if "." in target:
            path, prop = target.rsplit(".", 1)
            return {"prop": prop, "path": path, "decl": "assign", "init": m.group(2), "scope": "object"}
        return {"prop": target, "path": "", "decl": "assign", "init": m.group(2), "scope": "global"}

    return None


# ------------------------------------------------------------
# Annotation body
# ------------------------------------------------------------
def _parse_body(body):
    """Parses what follows '@explore'. Returns (spec, issues)."""
    spec = {}
    issues = []
    tokens = []
    pos = 0
    body = body.strip()
    while pos < len(body):
        m = _TOKEN_RE.match(body, pos)
        if not m or m.end() == pos:
            break
        tokens.append(m)
        pos = m.end()

    for idx, t in enumerate(tokens):
        if t.group("key"):
            key, val = t.group("key").lower(), t.group("val")
            if key in ("label", "group"):
                spec[key] = _unquote(val)
            elif key in ("path", "name"):
                spec[key] = _unquote(val)
            elif key == "labels":
                spec["labels"] = _split_list(val) if val.startswith("[") else _unquote(val).split("|")
            elif key == "labels-range":
                spec["labels_range"] = _split_list(val)
            elif key == "choices":
                spec["choices_raw"] = _split_list(val)
            elif key == "range":
                items = _split_list(val)
                if len(items) == 2:
                    spec["range"] = items
                else:
                    issues.append(("warning", f"invalid range ignored: {val}"))
            elif key == "type":
                t_ = TYPE_ALIASES.get(_unquote(val).lower())
                if t_:
                    spec["type"] = t_
                    if _unquote(val).lower() in ("bool", "boolean"):
                        spec["bool"] = True
                else:
                    issues.append(("warning", f"unknown type ignored: {val}"))
            else:
                issues.append(("warning", f"unknown option ignored: {key}="))
            continue

        if t.group("bracket"):
            items = _split_list(t.group("bracket"))
            if spec.get("type") == "choice" or len(items) != 2:
                spec["choices_raw"] = items
            else:
                spec["range"] = items
            continue

        word = t.group("word")
        lw = word.lower()
        if lw in TYPE_ALIASES and "type" not in spec:
            spec["type"] = TYPE_ALIASES[lw]
            if lw in ("bool", "boolean"):
                spec["bool"] = True
        elif ".." in word:
            lo, hi = word.split("..", 1)
            if lo and hi:
                spec["range"] = [lo, hi]
            else:
                issues.append(("warning", f"invalid range ignored: {word}"))
        elif "|" in word:
            spec["labels"] = [w for w in word.split("|")]
            spec["type"] = spec.get("type", "choice")
        elif idx == 0 and _PATH_RE.match(word):
            spec["target"] = word
        else:
            issues.append(("warning", f"token ignored: {word}"))

    return spec, issues


def _annotation_on(line):
    m = _ANNOTATION_RE.search(line)
    if not m:
        return None
    return m


# ------------------------------------------------------------
# Row construction
# ------------------------------------------------------------
def _suggest_range(value, integer):
    if value == 0:
        return (0, 10) if integer else (0, 1)
    lo, hi = sorted((value / 2, value * 2))
    if integer:
        lo, hi = math.floor(lo), math.ceil(hi)
        if lo == hi:
            hi = lo + 1
    return lo, hi


def _build_row(spec, decl, file, line_no, raw):
    """Merges the annotation spec and the declaration found in the code."""
    row = {
        "enabled": True,
        "key": "",
        "prop": "",
        "path": None,
        "inferred_path": None,
        "type": None,
        "range": ["", ""],
        "choices": "",
        "labels": "",
        "labels_range": "",
        "label": spec.get("label", ""),
        "group": spec.get("group", ""),
        "file": file,
        "line": line_no,
        "annotation": raw,
        "annotated": raw is not None,
        "decl": decl.get("decl") if decl else None,
        "init": None,
        "notes": [],  # (level, message) from parsing / inference
    }

    # Target
    if spec.get("target"):
        target = spec["target"]
        if "." in target:
            row["path"], row["prop"] = target.rsplit(".", 1)
        else:
            row["path"], row["prop"] = "", target
        row["inferred_path"] = row["path"]
        row["decl"] = "detached"
    elif decl:
        row["prop"] = decl["prop"]
        row["path"] = decl["path"]
        row["inferred_path"] = decl["path"]
        if decl.get("scope") == "local":
            row["enabled"] = False
            row["notes"].append(("ignored", "local variable (declared inside a function): it can't be reached from outside"))
        elif decl.get("decl") == "const" and decl.get("scope") == "global":
            row["enabled"] = False
            row["notes"].append(("ignored", "declared with const: its value can't be changed"))
        if decl.get("decl") == "this" and decl["path"] is None:
            cls = decl.get("class")
            hint = f" (add '// @explore-path ...' above class {cls})" if cls else ""
            row["notes"].append(("info", "the object holding this.%s can't be inferred%s" % (decl["prop"], hint)))
    else:
        row["notes"].append(("warning", "no declaration found for this annotation"))

    if spec.get("path") is not None:
        row["path"] = spec["path"]
    row["key"] = spec.get("name") or row["prop"]

    # Initial value
    lit_kind, lit_val = _parse_literal(decl.get("init") if decl and not spec.get("target") else None)
    if lit_kind:
        row["init"] = lit_val
    elif decl and decl.get("init") and not spec.get("target"):
        row["init_expr"] = decl["init"].strip().rstrip(";,").strip()

    # Type
    t = spec.get("type")
    rng = spec.get("range")
    row["type_explicit"] = bool(t)
    row["range_explicit"] = bool(rng)
    choices_raw = spec.get("choices_raw")
    labels = spec.get("labels")
    if t is None:
        if choices_raw is not None or labels is not None:
            t = "choice"
        elif lit_kind == "bool":
            t = "choice"
        elif rng:
            bounds_int = all(_is_int_literal(b) for b in rng)
            t = "integer" if bounds_int and lit_kind in (None, "int") else "float"
        elif lit_kind == "int":
            t = "integer"
        else:
            t = "float"
        if raw is not None:
            row["notes"].append(("info", f"type inferred: {t}"))
    row["type"] = t

    # Range / choices
    if t in ("float", "integer"):
        if rng:
            row["range"] = [rng[0].strip(), rng[1].strip()]
        elif lit_kind in ("int", "float"):
            lo, hi = _suggest_range(lit_val, t == "integer")
            row["range"] = [_fmt_num(lo), _fmt_num(hi)]
            row["suggested"] = True
    else:
        if choices_raw is not None:
            row["choices"] = ", ".join(c.strip() for c in choices_raw)
        elif labels is not None:
            row["choices"] = ", ".join(str(i) for i in range(len(labels)))
        elif lit_kind == "bool" or spec.get("bool"):
            row["choices"] = "0, 1"
            row["notes"].append(("warning", "boolean turned into choice [0,1]: a '=== true' test in your code won't work anymore"))
            if not labels:
                labels = ["false", "true"]
        if labels is not None:
            row["labels"] = ", ".join(labels)

    if spec.get("labels_range"):
        row["labels_range"] = ", ".join(spec["labels_range"])

    return row


# ------------------------------------------------------------
def scan_source(text, file):
    """Scans one JS source. Returns (rows, candidates)."""
    lines = text.split("\n")
    code_lines, stacks = _scan_structure(lines)

    # First pass : @explore-path annotations -> class paths
    class_paths = {}
    pending_path = None
    for i, line in enumerate(lines):
        m = _annotation_on(line)
        if m and m.group("kind") == "-path":
            pending_path = m.group("body").strip().split()[0] if m.group("body").strip() else None
            continue
        cm = _OWNER_CLASS_RE.search(code_lines[i])
        if cm and pending_path is not None:
            class_paths[cm.group(1)] = pending_path
            pending_path = None
        elif code_lines[i].strip() and pending_path is not None and not cm:
            # annotation must directly precede the class (comments / blank allowed)
            pending_path = None

    rows = []
    annotated_lines = set()

    for i, line in enumerate(lines):
        m = _annotation_on(line)
        if not m or m.group("kind") == "-path":
            continue

        raw = line[m.start():].strip()
        spec, issues = _parse_body(m.group("body"))

        decl = None
        decl_line = i
        if not spec.get("target"):
            if code_lines[i].strip():
                decl = _describe_declaration(_code_with_literals(line, m.start()), stacks[i], class_paths)
            else:
                # next non-empty, non-comment line
                j = i + 1
                while j < len(lines) and (not code_lines[j].strip()):
                    if _annotation_on(lines[j]):
                        break
                    j += 1
                if j < len(lines) and code_lines[j].strip():
                    decl_line = j
                    decl = _describe_declaration(_code_with_literals(lines[j], _comment_start(lines[j])), stacks[j], class_paths)
            if decl and decl.get("multi"):
                issues.append(("warning", "this line declares several variables (%s): use the detached form '@explore <name> ...'"
                               % ", ".join(decl["multi"])))
                decl = None

        row = _build_row(spec, decl, file, i + 1, raw)
        row["decl_line"] = decl_line + 1
        row["notes"] = [(lvl, msg) for lvl, msg in issues] + row["notes"]
        rows.append(row)
        if not spec.get("target"):
            annotated_lines.add(decl_line)

    known = {(r.get("path"), r.get("prop")) for r in rows}
    candidates = _find_candidates(lines, code_lines, stacks, class_paths, annotated_lines, known, file)
    return rows, candidates


def _comment_start(line):
    """Index of a trailing '//' comment, outside strings (approximation)."""
    in_str = None
    i = 0
    while i < len(line):
        c = line[i]
        if in_str:
            if c == "\\":
                i += 2
                continue
            if c == in_str:
                in_str = None
        elif c in "\"'`":
            in_str = c
        elif line.startswith("//", i):
            return i
        i += 1
    return len(line)


def _code_with_literals(line, end):
    """The code part of a line (before its comment), literals kept intact."""
    return line[:end].rstrip()


def _find_candidates(lines, code_lines, stacks, class_paths, annotated_lines, known, file):
    """Non-annotated declarations with a numeric / boolean literal value
    that could become parameters (offered in the 'add a variable' menu).
    Each variable of a multiple declaration ('var a = 1, b = 2;') is a
    candidate of its own, annotated with the detached form once chosen."""
    out = []
    for i, line in enumerate(lines):
        if i in annotated_lines or not code_lines[i].strip():
            continue
        if _annotation_on(line):
            continue
        code = _code_with_literals(line, _comment_start(line))
        for decl in _describe_declarations(code, stacks[i], class_paths) or []:
            if decl.get("scope") == "local" or decl.get("decl") == "const" and decl.get("scope") == "global":
                continue
            if decl["decl"] == "assign":
                continue
            if decl["decl"] == "this" and decl["path"] is None:
                continue
            if decl["path"] is None or (decl["path"], decl["prop"]) in known:
                continue
            kind, _ = _parse_literal(decl.get("init"))
            if kind is None:
                continue
            row = _build_row({}, decl, file, i + 1, None)
            row["decl_line"] = i + 1
            if decl.get("multi"):
                row["detached"] = True
            out.append(row)
            if len(out) >= MAX_CANDIDATES:
                return out
    return out


# ------------------------------------------------------------
# Assignments to explored global variables inside functions
# ------------------------------------------------------------
_STMT_ASSIGN_RE = re.compile(rf"^\s*({IDENT})\s*=(?!=)\s*(.+?)\s*$", re.S)
_RANDOM_RHS_RE = re.compile(
    r"^(?:(int|floor|round|ceil|Math\.floor|Math\.round|Math\.ceil)\s*\(\s*)?"
    r"random\s*\(\s*([^,()]+?)\s*(?:,\s*([^,()]+?)\s*)?\)\s*(\))?$"
)


def _outer_function(stack):
    for entry in stack:
        if entry["kind"] == "function":
            return entry
    return None


def find_assignments(text, file, names):
    """Statements 'NAME = ...' inside a function, NAME being one of the
    global variables `names`. Such a line overwrites the value the tool has
    just set (typically draw() drawing its own random values).
    Returns dicts : file, line (1-based), name, code, func (outermost
    function), single (the line holds only this statement, it can safely be
    commented out), random_range ([lo, hi] or None), integer."""
    if not names:
        return []
    lines = text.split("\n")
    code_lines, stacks = _scan_structure(lines)
    out = []
    for i, line in enumerate(lines):
        if not code_lines[i].strip():
            continue
        func = _outer_function(stacks[i])
        if func is None:
            continue
        code = _code_with_literals(line, _comment_start(line))
        statements = [st for st in _split_top_level(code, ";") if st.strip()]
        blanked = code_lines[i]
        balanced = all(blanked.count(a) == blanked.count(b) for a, b in ("()", "[]", "{}"))
        for st in statements:
            m = _STMT_ASSIGN_RE.match(st)
            if not m or m.group(1) not in names:
                continue
            rhs = m.group(2).strip()
            random_range, integer = None, False
            rm = _RANDOM_RHS_RE.match(rhs)
            if rm and bool(rm.group(1)) == bool(rm.group(4)):
                a, b = rm.group(2), rm.group(3)
                lo, hi = ("0", a) if b is None else (a, b)
                if _BOUND_EXPR_RE.match(lo) and _BOUND_EXPR_RE.match(hi):
                    random_range = [lo.strip(), hi.strip()]
                    integer = bool(rm.group(1))
            out.append({
                "id": f"{file}:{i + 1}",
                "file": file,
                "line": i + 1,
                "name": m.group(1),
                "code": line.strip(),
                "func": func.get("name") or "",
                "single": len(statements) == 1 and balanced,
                "random_range": random_range,
                "integer": integer,
            })
    return out


NEUTRALIZED_PREFIX = "// [ParamExplorer] "


def neutralize_lines(text, line_numbers):
    """Comments out whole lines (1-based numbers) : '  M = random(0,20);' ->
    '  // [ParamExplorer] M = random(0,20);'. Line count is kept."""
    lines = text.split("\n")
    for n in line_numbers:
        idx = n - 1
        if 0 <= idx < len(lines) and lines[idx].strip():
            indent = re.match(r"^\s*", lines[idx]).group(0)
            lines[idx] = indent + NEUTRALIZED_PREFIX + lines[idx][len(indent):]
    return "\n".join(lines)


def function_code(text):
    """{name: code} of each named top-level function, strings and comments
    blanked (for simple regex checks on what setup() / draw() do)."""
    lines = text.split("\n")
    code_lines, stacks = _scan_structure(lines)
    out = {}
    for i, code in enumerate(code_lines):
        func = _outer_function(stacks[i])
        if func is not None and func.get("name"):
            out.setdefault(func["name"], []).append(code)
    return {name: "\n".join(c) for name, c in out.items()}


def apply_random_hints(rows, assignments):
    """A global variable drawn by 'X = random(a, b)' in the code gets [a, b]
    as range (and float / integer as type) unless the annotation gives them."""
    first = {}
    for a in assignments:
        if a["random_range"] and a["name"] not in first:
            first[a["name"]] = a
    for row in rows:
        a = first.get(row.get("prop"))
        if a is None or row.get("path") != "" or row.get("type") == "choice" or row.get("range_explicit"):
            continue
        if not row.get("type_explicit"):
            row["type"] = "integer" if a["integer"] else "float"
        row["range"] = list(a["random_range"])
        row["suggested"] = True
        row["notes"] = list(row.get("notes") or []) + [
            ("info", "range taken from '%s' (%s line %d)" % (a["code"].rstrip(";"), a["file"], a["line"]))
        ]


# ------------------------------------------------------------
# Validation (shared rules with the frontend table, authoritative here)
# ------------------------------------------------------------
def _choices_list(s):
    return [c.strip() for c in str(s or "").split(",") if c.strip() != ""]


def _labels_list(s):
    if isinstance(s, list):
        return [str(x) for x in s]
    return [c.strip() for c in str(s or "").split(",") if c.strip() != ""]


def validate_row(row, duplicate_keys=()):
    """Returns a list of (level, message); level in error/warning/info."""
    issues = []
    key = (row.get("key") or "").strip()
    if not key:
        issues.append(("error", "empty key"))
    elif not _IDENT_RE.match(key):
        issues.append(("error", "invalid key (must be a JS identifier)"))
    elif key in duplicate_keys:
        issues.append(("error", "duplicate key"))

    prop = (row.get("prop") or "").strip()
    if not _IDENT_RE.match(prop or ""):
        issues.append(("error", "invalid variable / property name"))

    path = row.get("path")
    if path is None:
        issues.append(("error", "missing path"))
    elif path != "" and not _PATH_RE.match(path.strip()):
        issues.append(("error", "invalid path"))

    t = row.get("type")
    if t not in TYPES:
        issues.append(("error", "unknown type"))
    elif t in ("float", "integer"):
        rng = row.get("range") or ["", ""]
        lo, hi = (str(rng[0]).strip(), str(rng[1]).strip()) if len(rng) == 2 else ("", "")
        if not lo or not hi:
            issues.append(("error", "missing range"))
        elif not _BOUND_EXPR_RE.match(lo) or not _BOUND_EXPR_RE.match(hi):
            issues.append(("error", "invalid range bound"))
        elif _is_number(lo) and _is_number(hi):
            if _num(lo) >= _num(hi):
                issues.append(("error", "min ≥ max"))
            elif t == "integer" and not (_is_int_literal(lo) and _is_int_literal(hi)):
                issues.append(("error", "integer bounds expected"))
        else:
            issues.append(("info", "JS expression evaluated at runtime"))
        if row.get("suggested"):
            issues.append(("warning", "suggested range"))
    else:
        choices = _choices_list(row.get("choices"))
        if not choices:
            issues.append(("error", "missing choices"))
        elif not all(_is_int_literal(c) for c in choices):
            issues.append(("error", "choices must be integers"))
        else:
            if [int(c) for c in choices] != list(range(len(choices))):
                issues.append(("warning", "the UI expects choices 0, 1, 2…"))
            labels = _labels_list(row.get("labels"))
            if labels and len(labels) != len(choices):
                issues.append(("warning", "labels count differs from choices"))

    lr = _labels_list(row.get("labels_range"))
    if lr and len(lr) != 2:
        issues.append(("warning", "labels-range expects 2 values"))

    # Static notes from the scan (never blocking : what they describe is
    # caught above by the checks on the current values)
    for lvl, msg in row.get("notes") or []:
        if lvl in ("warning", "info"):
            if msg.startswith("the object holding") and path is not None:
                continue
            issues.append((lvl, msg))
    return issues


def validate_rows(rows):
    enabled = [r for r in rows if r.get("enabled")]
    seen, dups = set(), set()
    for r in enabled:
        k = (r.get("key") or "").strip()
        if k in seen:
            dups.add(k)
        seen.add(k)
    return [validate_row(r, dups) if r.get("enabled") else [] for r in rows]


# ------------------------------------------------------------
# Code generation
# ------------------------------------------------------------
def _js_str(s):
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


def _js_list_str(items):
    return "[" + ", ".join(_js_str(x) for x in items) + "]"


def render_parameter_entries(rows, indent="    "):
    """Lines of the object given to paramExplorer.setParameters()."""
    lines = []
    width = max([len(_js_str(r["key"].strip())) for r in rows] or [0])
    for r in rows:
        key = r["key"].strip()
        parts = [f"'type' : {_js_str(r['type'])}"]
        if r["type"] in ("float", "integer"):
            lo, hi = (str(x).strip() for x in r["range"])
            parts.append(f"'range' : [{lo}, {hi}]")
        else:
            parts.append(f"'choices' : [{', '.join(_choices_list(r['choices']))}]")
            labels = _labels_list(r.get("labels"))
            if labels:
                parts.append(f"'labels' : {_js_list_str(labels)}")
        parts.append(f"'path' : {_js_str((r.get('path') or '').strip())}")
        prop = (r.get("prop") or "").strip()
        if prop and prop != key:
            parts.append(f"'prop' : {_js_str(prop)}")
        if (r.get("label") or "").strip():
            parts.append(f"'label' : {_js_str(r['label'].strip())}")
        lr = _labels_list(r.get("labels_range"))
        if len(lr) == 2:
            parts.append(f"'labels-range' : {_js_list_str(lr)}")
        lines.append(f"{indent}{_js_str(key).ljust(width)} : {{{', '.join(parts)}}},")
    return lines


def render_groups(rows, indent="    "):
    groups = {}
    for r in rows:
        g = (r.get("group") or "").strip()
        if g:
            groups.setdefault(g, []).append(r["key"].strip())
    if not groups:
        return None
    lines = [f"{indent}{{'name' : {_js_str(g)}, 'keys' : {_js_list_str(keys)}}}," for g, keys in groups.items()]
    return lines


def render_annotation(row):
    """Canonical annotation reflecting the validated row."""
    parts = ["// @explore"]
    path = (row.get("path") or "").strip()
    detached = bool(row.get("detached")) or row.get("decl") == "detached"
    if detached:
        # explicit target : 'var a = 1, b = 2;' or annotation away from the code
        prop = (row.get("prop") or "").strip()
        parts.append(f"{path}.{prop}" if path else prop)
    t = row["type"]
    parts.append(t)
    if t in ("float", "integer"):
        lo, hi = (str(x).strip() for x in row["range"])
        parts.append(f"{lo}..{hi}" if " " not in lo + hi else f"range=[{lo},{hi}]")
    else:
        parts.append("[" + ",".join(_choices_list(row["choices"])) + "]")
        labels = _labels_list(row.get("labels"))
        if labels:
            parts.append("labels=" + json.dumps(labels, ensure_ascii=False))
    if not detached and (path != (row.get("inferred_path") or "") or row.get("decl") == "this"):
        parts.append(f"path={path}" if path else 'path=""')
    key, prop = row["key"].strip(), (row.get("prop") or "").strip()
    if key != prop:
        parts.append(f"name={key}")
    if (row.get("label") or "").strip():
        parts.append("label=" + json.dumps(row["label"].strip(), ensure_ascii=False))
    if (row.get("group") or "").strip():
        parts.append("group=" + json.dumps(row["group"].strip(), ensure_ascii=False))
    lr = _labels_list(row.get("labels_range"))
    if len(lr) == 2:
        parts.append("labels-range=" + json.dumps(lr, ensure_ascii=False))
    return " ".join(parts)


def rewrite_annotations(text, rows):
    """Rewrites (annotated rows) or inserts (candidate rows) the @explore
    comment of each row in a source text. Rows reference 1-based 'line'
    (annotation line) and 'decl_line'. Returns (text, n_changed, warnings)."""
    lines = text.split("\n")
    warnings = []
    edits = []
    for order, r in enumerate(rows):
        if r.get("annotated"):
            idx = int(r["line"]) - 1
            if idx < 0 or idx >= len(lines) or not _annotation_on(lines[idx]):
                warnings.append(f"{r['file']}:{r['line']} annotation not found anymore, not rewritten")
                continue
            edits.append(("replace", idx, order, r))
        else:
            idx = int(r.get("decl_line") or r["line"]) - 1
            if idx < 0 or idx >= len(lines):
                continue
            edits.append(("insert", idx, order, r))

    # bottom-up so inserted lines don't shift the next edits ; several
    # insertions above the same line keep the rows order
    for kind, idx, _, r in sorted(edits, key=lambda e: (e[1], e[2]), reverse=True):
        ann = render_annotation(r)
        if kind == "replace":
            m = _annotation_on(lines[idx])
            lines[idx] = lines[idx][: m.start()] + ann
        else:
            indent = re.match(r"^\s*", lines[idx]).group(0)
            lines.insert(idx, indent + ann)
    return "\n".join(lines), len(edits), warnings
