// ------------------------------------------------------------
async function loadProjects()
{
  const response = await fetch('/projects/list', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: '{}',
  });
  const data = await response.json();
  if (data.status !== 'ok')
    throw new Error(data.message || 'failed to load projects');
  return data.projects;
}

// ------------------------------------------------------------
function createProjectCard(project)
{
  const card = document.createElement('div');
  card.className = 'project-card';

  const thumb = document.createElement('div');
  thumb.className = 'project-thumb';
  renderThumb(thumb, project.thumbnail_url);

  thumb.addEventListener('dragover', (e) => {
    e.preventDefault();
    thumb.classList.add('drag-over');
  });
  thumb.addEventListener('dragleave', () => {
    thumb.classList.remove('drag-over');
  });
  thumb.addEventListener('drop', (e) => {
    e.preventDefault();
    thumb.classList.remove('drag-over');
    handleThumbnailDrop(project.name, thumb, e.dataTransfer.files);
  });

  const title = document.createElement('a');
  title.className = 'project-title';
  title.href = project.url;
  title.textContent = project.title;

  const deleteBtn = document.createElement('button');
  deleteBtn.className = 'project-delete';
  deleteBtn.type = 'button';
  deleteBtn.textContent = 'Delete';
  deleteBtn.title = 'Move this project to the trash';
  deleteBtn.addEventListener('click', () => handleDeleteProject(project, card));

  const footer = document.createElement('div');
  footer.className = 'project-footer';
  footer.appendChild(title);
  footer.appendChild(deleteBtn);

  card.appendChild(thumb);
  card.appendChild(footer);
  return card;
}

// ------------------------------------------------------------
async function handleDeleteProject(project, card)
{
  const confirmed = window.confirm(
    `Move "${project.title}" to the trash (backend/data/trash/)?\n` +
    `The project will not be permanently deleted, but removed from the gallery.`
  );
  if (!confirmed)
    return;

  try
  {
    const response = await fetch('/projects/trash', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: project.name}),
    });
    const data = await response.json();
    if (data.status !== 'ok')
      throw new Error(data.message || 'failed to trash project');

    card.remove();
  }
  catch (e)
  {
    console.error('❌ error trashing project:', e);
    window.alert(`Could not delete the project: ${e.message}`);
  }
}

// ------------------------------------------------------------
function renderThumb(thumb, thumbnailUrl)
{
  thumb.innerHTML = '';
  if (thumbnailUrl)
  {
    const img = document.createElement('img');
    img.src = thumbnailUrl;
    thumb.appendChild(img);
  }
  else
  {
    const placeholder = document.createElement('div');
    placeholder.className = 'placeholder';
    placeholder.textContent = 'Drag an image here';
    thumb.appendChild(placeholder);
  }
}

// ------------------------------------------------------------
function handleThumbnailDrop(projectName, thumb, files)
{
  const file = files && files[0];
  if (!file || !file.type.startsWith('image/'))
    return;

  const reader = new FileReader();
  reader.onload = async () => {
    const imageData = reader.result.split(',')[1];
    try
    {
      const response = await fetch('/projects/save_thumbnail', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name: projectName, image_data: imageData}),
      });
      const data = await response.json();
      if (data.status !== 'ok')
        throw new Error(data.message || 'failed to save thumbnail');
      renderThumb(thumb, data.thumbnail_url);
    }
    catch (e)
    {
      console.error('❌ error saving thumbnail:', e);
    }
  };
  reader.readAsDataURL(file);
}

// ------------------------------------------------------------
async function refreshGallery()
{
  const grid = document.getElementById('gallery-grid');
  try
  {
    const projects = await loadProjects();
    grid.innerHTML = '';
    for (const project of projects)
      grid.appendChild(createProjectCard(project));
  }
  catch (e)
  {
    console.error('❌ error loading projects:', e);
  }
}

// ------------------------------------------------------------
// Import state : rows of the parameters table (see backend/explore_annotations.py)
let importState = {rows: [], candidates: [], overrides: []};

// ------------------------------------------------------------
function setImportStep(step)
{
  const modal = document.getElementById('import-modal');
  document.getElementById('import-form').hidden    = step !== 'form';
  document.getElementById('import-params').hidden  = step !== 'params';
  document.getElementById('import-results').hidden = step !== 'results';
  modal.classList.toggle('wide', step === 'params');
}

// ------------------------------------------------------------
function resetImportModal()
{
  document.getElementById('import-form').reset();
  setImportStep('form');

  document.getElementById('import-index-select-wrapper').hidden = true;
  document.getElementById('import-index-file').innerHTML = '';

  for (const id of ['import-error', 'import-params-error'])
  {
    const box = document.getElementById(id);
    box.hidden = true;
    box.textContent = '';
  }

  const submitBtn = document.getElementById('btn-import-submit');
  submitBtn.disabled = false;
  submitBtn.textContent = 'Analyze';

  importState = {rows: [], candidates: [], overrides: []};
}

// ------------------------------------------------------------
// Scans source_path for index*.html candidates and fills the <select>.
// Returns true if at least one candidate was found and is selectable.
async function scanSourceFolder()
{
  const sourcePath = document.getElementById('import-source-path').value.trim();
  const wrapper = document.getElementById('import-index-select-wrapper');
  const select = document.getElementById('import-index-file');
  const errorBox = document.getElementById('import-error');

  wrapper.hidden = true;
  select.innerHTML = '';

  if (!sourcePath)
    return false;

  try
  {
    const response = await fetch('/projects/list_index_files', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({source_path: sourcePath}),
    });
    const data = await response.json();
    if (data.status !== 'ok')
      throw new Error(data.message || 'failed to scan folder');

    if (data.files.length === 0)
    {
      errorBox.textContent = `No "index*.html" file found in this folder.`;
      errorBox.hidden = false;
      return false;
    }

    for (const file of data.files)
    {
      const option = document.createElement('option');
      option.value = file;
      option.textContent = file;
      select.appendChild(option);
    }

    errorBox.hidden = true;
    wrapper.hidden = false;
    return true;
  }
  catch (e)
  {
    errorBox.textContent = e.message;
    errorBox.hidden = false;
    return false;
  }
}

// ------------------------------------------------------------
function fillList(listEl, items)
{
  listEl.innerHTML = '';
  for (const item of items)
  {
    const li = document.createElement('li');
    li.textContent = item;
    listEl.appendChild(li);
  }
}

// ------------------------------------------------------------
function showImportResults(result)
{
  setImportStep('results');

  document.getElementById('import-results-summary').textContent =
    `"${result.title}" was imported into examples/${result.folder_name}/ ` +
    `(from ${result.source_index_file}).` +
    (result.p5js_project
      ? ''
      : ' sketch.js was generated from the generic ParamExplorer template (setup()/draw() from the source script was not carried over).');

  const paramsBox = document.getElementById('import-results-params');
  if (result.parameters && result.parameters.length)
  {
    fillList(document.getElementById('import-results-params-list'), result.parameters.map(p =>
      `${p.key} · ${p.type} ${p.type === 'choice' ? `[${p.choices}]` : `[${p.range.join(', ')}]`} · ${p.path ? p.path : '(global)'}`
    ));
    paramsBox.hidden = false;
  }
  else
  {
    paramsBox.hidden = true;
  }

  const warningsBox = document.getElementById('import-results-warnings');
  if (result.warnings && result.warnings.length)
  {
    fillList(document.getElementById('import-results-warnings-list'), result.warnings);
    warningsBox.hidden = false;
  }
  else
  {
    warningsBox.hidden = true;
  }

  const todosBox = document.getElementById('import-results-todos');
  if (result.todos && result.todos.length)
  {
    fillList(document.getElementById('import-results-todos-list'), result.todos);
    todosBox.hidden = false;
  }
  else
  {
    todosBox.hidden = true;
  }

  const filesBox = document.getElementById('import-results-files');
  const fileLabels = (result.files_copied || []).map((f) => `${f.source} → ${f.dest}`);
  if (result.entry_script)
    fileLabels.push(`${result.entry_script.source} → ${result.entry_script.dest} (entry point)`);
  if (fileLabels.length === 0)
    fileLabels.push('(no files copied)');
  fillList(document.getElementById('import-results-files-list'), fileLabels);
  filesBox.hidden = false;

  document.getElementById('import-results-open').href = result.url;
}

// ------------------------------------------------------------
function getImportFormValues()
{
  return {
    folder_name:    document.getElementById('import-folder-name').value.trim(),
    source_path:    document.getElementById('import-source-path').value.trim(),
    index_filename: document.getElementById('import-index-file').value,
    p5js_project:   document.getElementById('import-p5js').checked,
  };
}

// ------------------------------------------------------------
// Step 1 -> 2 : analyze the source project (read-only)
async function handleImportSubmit(e)
{
  e.preventDefault();

  const wrapper = document.getElementById('import-index-select-wrapper');
  const errorBox = document.getElementById('import-error');
  const submitBtn = document.getElementById('btn-import-submit');

  errorBox.hidden = true;

  // The <select> may not be populated yet (e.g. user pasted the path and
  // hit Enter without leaving the field) — scan first, then let the user
  // confirm the pre-selected choice with a second submit.
  if (wrapper.hidden)
  {
    await scanSourceFolder();
    if (wrapper.hidden)
      return;
  }

  const values = getImportFormValues();

  submitBtn.disabled = true;
  submitBtn.textContent = 'Analyzing…';

  try
  {
    const response = await fetch('/projects/scan', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        source_path: values.source_path,
        index_filename: values.index_filename,
        p5js_project: values.p5js_project,
      }),
    });
    const data = await response.json();
    if (data.status !== 'ok')
      throw new Error(data.message || 'analysis failed');

    importState = {
      rows: data.parameters,
      candidates: data.candidates,
      overrides: data.overrides || [],
      filesScanned: data.files_scanned,
      scanWarnings: data.warnings || [],
    };

    // Variables drawn at random in draw() are the ones the sketch explores
    // by itself : offered as parameters right away
    const drawn = new Set(importState.overrides.filter(o => o.neutralize && o.random_range).map(o => o.name));
    importState.candidates = importState.candidates.filter(c => {
      if (c.path !== '' || !drawn.has(c.prop)) return true;
      c.enabled = true;
      importState.rows.push(c);
      return false;
    });

    showParamsStep();
  }
  catch (e)
  {
    errorBox.textContent = e.message;
    errorBox.hidden = false;
  }
  finally
  {
    submitBtn.disabled = false;
    submitBtn.textContent = 'Analyze';
  }
}

// ------------------------------------------------------------
// Parameters table
// ------------------------------------------------------------
const PARAM_IDENT_RE  = /^[A-Za-z_$][\w$]*$/;
const PARAM_PATH_RE   = /^[A-Za-z_$][\w$]*(\.[A-Za-z_$][\w$]*)*$/;
const PARAM_BOUND_RE  = /^[\w$.+\-*/%() ]+$/;
const PARAM_NUMBER_RE = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;
const PARAM_INT_RE    = /^[+-]?\d+$/;

function splitList(s)
{
  return String(s ?? '').split(',').map(x => x.trim()).filter(x => x !== '');
}

// Mirror of validate_row() in backend/explore_annotations.py (the backend
// check stays authoritative at import time)
function validateParamRow(row, duplicateKeys)
{
  const issues = [];
  const key = (row.key || '').trim();
  if (!key)                         issues.push(['error', 'empty key']);
  else if (!PARAM_IDENT_RE.test(key)) issues.push(['error', 'invalid key (must be a JS identifier)']);
  else if (duplicateKeys.has(key))  issues.push(['error', 'duplicate key']);

  if (!PARAM_IDENT_RE.test((row.prop || '').trim()))
    issues.push(['error', 'invalid variable / property name']);

  if (row.path === null || row.path === undefined) issues.push(['error', 'missing path']);
  else if (row.path !== '' && !PARAM_PATH_RE.test(row.path.trim())) issues.push(['error', 'invalid path']);

  if (row.type === 'float' || row.type === 'integer')
  {
    const [lo, hi] = (row.range || ['', '']).map(x => String(x).trim());
    if (!lo || !hi)                                         issues.push(['error', 'missing range']);
    else if (!PARAM_BOUND_RE.test(lo) || !PARAM_BOUND_RE.test(hi)) issues.push(['error', 'invalid range bound']);
    else if (PARAM_NUMBER_RE.test(lo) && PARAM_NUMBER_RE.test(hi))
    {
      if (parseFloat(lo) >= parseFloat(hi))                 issues.push(['error', 'min ≥ max']);
      else if (row.type === 'integer' && !(PARAM_INT_RE.test(lo) && PARAM_INT_RE.test(hi)))
        issues.push(['error', 'integer bounds expected']);
    }
    else                                                    issues.push(['info', 'JS expression evaluated at runtime']);
    if (row.suggested)                                      issues.push(['warning', 'suggested range']);
  }
  else if (row.type === 'choice')
  {
    const choices = splitList(row.choices);
    if (!choices.length)                                   issues.push(['error', 'missing choices']);
    else if (!choices.every(c => PARAM_INT_RE.test(c)))    issues.push(['error', 'choices must be integers']);
    else
    {
      if (choices.some((c, i) => parseInt(c) !== i))       issues.push(['warning', 'the UI expects choices 0, 1, 2…']);
      const labels = splitList(row.labels);
      if (labels.length && labels.length !== choices.length) issues.push(['warning', 'labels count differs from choices']);
    }
  }
  else
  {
    issues.push(['error', 'unknown type']);
  }

  const lr = splitList(row.labels_range);
  if (lr.length && lr.length !== 2) issues.push(['warning', 'labels-range expects 2 values']);

  for (const [lvl, msg] of (row.notes || []))
  {
    if (lvl !== 'warning' && lvl !== 'info') continue;
    if (msg.startsWith('the object holding') && row.path !== null && row.path !== undefined) continue;
    issues.push([lvl, msg]);
  }

  return issues;
}

function isIgnoredRow(row)
{
  return (row.notes || []).some(([lvl]) => lvl === 'ignored');
}

function activeRows()
{
  return importState.rows.filter(r => r.enabled && !isIgnoredRow(r));
}

function duplicateKeys()
{
  const seen = new Set(), dups = new Set();
  for (const r of activeRows())
  {
    const k = (r.key || '').trim();
    if (seen.has(k)) dups.add(k);
    seen.add(k);
  }
  return dups;
}

// ------------------------------------------------------------
function statusOf(issues)
{
  const errors   = issues.filter(i => i[0] === 'error');
  const warnings = issues.filter(i => i[0] === 'warning');
  const infos    = issues.filter(i => i[0] === 'info' && !i[1].startsWith('type inferred'));
  if (errors.length)   return {cls: 'error',   text: errors[0][1],   count: errors.length};
  if (warnings.length) return {cls: 'warning', text: warnings[0][1], count: warnings.length};
  if (infos.length)    return {cls: 'info',    text: infos[0][1],    count: infos.length};
  return {cls: 'ok', text: 'Complete', count: 1};
}

function el(tag, props = {}, children = [])
{
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props))
  {
    if (k === 'class') e.className = v;
    else if (k === 'text') e.textContent = v;
    else if (k === 'list' || k.startsWith('data-')) e.setAttribute(k, v);
    else if (k in e) e[k] = v;
    else e.setAttribute(k, v);
  }
  for (const c of [].concat(children)) if (c) e.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
  return e;
}

function textInput(value, onInput, props = {})
{
  const input = el('input', {type: 'text', value: value ?? '', ...props});
  input.addEventListener('input', () => onInput(input.value, input));
  return input;
}

function sourceLabel(row)
{
  let s = `${row.file}:${row.decl_line || row.line}`;
  if (row.prop && row.prop !== (row.key || '').trim()) s += ` · prop ${row.prop}`;
  else if (row.decl === 'this') s += ' · this.';
  else if (row.decl === 'detached' || row.detached) s += ' · detached';
  else if (row.decl === 'let' || row.decl === 'var') s += ` · ${row.decl}`;
  if (!row.annotated) s += ' · added';
  return s;
}

// ------------------------------------------------------------
function renderParamRow(row, index)
{
  const tr = el('tr');
  tr.dataset.index = index;

  if (isIgnoredRow(row))
  {
    const reason = row.notes.find(([lvl]) => lvl === 'ignored')[1];
    tr.className = 'ignored';
    tr.appendChild(el('td', {}, el('input', {type: 'checkbox', disabled: true})));
    tr.appendChild(el('td', {}, [el('span', {class: 'mono', text: row.key}), el('span', {class: 'src', text: `${row.file}:${row.line}`})]));
    tr.appendChild(el('td', {colSpan: 5, class: 'ignored-reason', text: reason}));
    tr.appendChild(el('td', {}, el('span', {class: 'param-status ignored', text: 'Ignored'})));
    return tr;
  }

  tr.classList.toggle('unchecked', !row.enabled);

  // Enabled
  const chk = el('input', {type: 'checkbox', checked: row.enabled});
  chk.addEventListener('change', () => { row.enabled = chk.checked; tr.classList.toggle('unchecked', !row.enabled); updateParamStatuses(); });
  tr.appendChild(el('td', {}, chk));

  // Key
  const src = el('span', {class: 'src', text: sourceLabel(row), title: row.annotation || ''});
  tr.appendChild(el('td', {}, [
    textInput(row.key, v => { row.key = v; src.textContent = sourceLabel(row); updateParamStatuses(); }, {class: 'mono', 'data-field': 'key'}),
    src,
  ]));

  // Path
  tr.appendChild(el('td', {}, textInput(row.path ?? '', v => {
    const t = v.trim();
    row.path = (t === '' && row.inferred_path === null) ? null : t;
    updateParamStatuses();
  }, {class: 'mono', list: 'import-params-paths', placeholder: row.inferred_path === null ? 'object?' : '(global)', 'data-field': 'path'})));

  // Type
  const typeSelect = el('select', {}, ['float', 'integer', 'choice'].map(t => el('option', {value: t, text: t, selected: row.type === t})));
  typeSelect.addEventListener('change', () => {
    row.type = typeSelect.value;
    if (row.type === 'choice' && !splitList(row.choices).length) row.choices = '0, 1';
    renderParamsTable();
  });
  tr.appendChild(el('td', {}, typeSelect));

  // Range or choices
  if (row.type === 'choice')
  {
    tr.appendChild(el('td', {class: 'stack'}, [
      textInput(row.choices, v => { row.choices = v; updateParamStatuses(); }, {placeholder: 'choices: 0, 1, 2', 'data-field': 'choices', title: 'Choices (integers)'}),
      textInput(row.labels, v => { row.labels = v; updateParamStatuses(); }, {placeholder: 'labels: A, B, C', title: 'Labels (optional)'}),
    ]));
  }
  else
  {
    const range = row.range || ['', ''];
    const mk = i => textInput(range[i], v => {
      row.range = [...(row.range || ['', ''])];
      row.range[i] = v;
      if (row.suggested) { delete row.suggested; tr.querySelectorAll('input.suggested').forEach(x => x.classList.remove('suggested')); }
      updateParamStatuses();
    }, {placeholder: i ? 'max' : 'min', class: row.suggested ? 'suggested' : '', 'data-field': 'range'});
    tr.appendChild(el('td', {class: 'stack'}, [
      el('div', {class: 'range'}, [mk(0), '..', mk(1)]),
      textInput(row.labels_range, v => { row.labels_range = v; updateParamStatuses(); }, {placeholder: 'labels-range (optional)', title: 'Labels shown at both ends of the slider, e.g. 0, π'}),
    ]));
  }

  // Label, group
  tr.appendChild(el('td', {}, textInput(row.label, v => { row.label = v; })));
  tr.appendChild(el('td', {}, textInput(row.group, v => { row.group = v; }, {list: 'import-params-groups'})));

  // Status
  tr.appendChild(el('td', {class: 'status-cell'}));
  return tr;
}

// ------------------------------------------------------------
function renderParamsTable()
{
  const tbody = document.querySelector('#import-params-table tbody');
  tbody.innerHTML = '';
  importState.rows.forEach((row, i) => tbody.appendChild(renderParamRow(row, i)));

  document.getElementById('import-params-empty').hidden = importState.rows.length > 0;

  // Paths suggestions
  const paths = new Set();
  for (const r of [...importState.rows, ...importState.candidates])
    if (r.path) paths.add(r.path);
  const dl = document.getElementById('import-params-paths');
  dl.innerHTML = '';
  for (const p of [...paths].sort()) dl.appendChild(el('option', {value: p}));

  // Groups suggestions
  const groups = new Set(importState.rows.map(r => (r.group || '').trim()).filter(g => g));
  const dlg = document.getElementById('import-params-groups');
  dlg.innerHTML = '';
  for (const g of [...groups].sort()) dlg.appendChild(el('option', {value: g}));

  renderCandidatesSelect();
  updateParamStatuses();
}

// ------------------------------------------------------------
// Assignments of explored global variables found in functions (scan
// 'overrides') : only those of the variables currently imported are shown
function renderOverrides()
{
  const names = new Set(activeRows().filter(r => (r.path ?? '') === '').map(r => r.prop));
  const shown = importState.overrides.filter(o => names.has(o.name));
  const list = document.getElementById('import-params-overrides-list');
  list.innerHTML = '';
  for (const o of shown)
  {
    const chk = el('input', {type: 'checkbox', checked: o.single && o.neutralize, disabled: !o.single});
    chk.addEventListener('change', () => { o.neutralize = chk.checked; });
    list.appendChild(el('li', {}, el('label', {
      title: o.single ? '' : 'Not a single statement on its line : comment it out by hand if needed',
    }, [
      chk,
      el('code', {text: o.code}),
      el('span', {class: 'src', text: `${o.file}:${o.line}${o.func ? ` · in ${o.func}()` : ''}`}),
    ])));
  }
  document.getElementById('import-params-overrides').hidden = shown.length === 0;
}

function overridesToNeutralize()
{
  const names = new Set(activeRows().filter(r => (r.path ?? '') === '').map(r => r.prop));
  return importState.overrides.filter(o => o.single && o.neutralize && names.has(o.name)).map(o => o.id);
}

// ------------------------------------------------------------
function renderCandidatesSelect()
{
  const select = document.getElementById('import-params-add');
  select.innerHTML = '';
  select.appendChild(el('option', {value: '', text: importState.candidates.length
    ? `Add a non-annotated variable… (${importState.candidates.length})`
    : 'No other variable found'}));
  if (importState.candidates.length > 1)
    select.appendChild(el('option', {value: '*', text: `All (${importState.candidates.length})`}));
  importState.candidates.forEach((c, i) => {
    const target = c.path ? `${c.path}.${c.prop}` : c.prop;
    select.appendChild(el('option', {value: String(i), text: `${target} (= ${c.init}) — ${c.file}:${c.line}`}));
  });
  select.disabled = importState.candidates.length === 0;
}

// ------------------------------------------------------------
function updateParamStatuses()
{
  const dups = duplicateKeys();
  const rows = document.querySelectorAll('#import-params-table tbody tr');
  let nErrors = 0;

  rows.forEach(tr => {
    const row = importState.rows[+tr.dataset.index];
    if (!row || isIgnoredRow(row)) return;

    const issues = validateParamRow(row, dups);
    const cell = tr.querySelector('.status-cell');
    cell.innerHTML = '';

    // Highlight fields in error
    const errs = issues.filter(i => i[0] === 'error').map(i => i[1]);
    const bad = {
      key:     errs.some(m => /key/.test(m)),
      path:    errs.some(m => /path/.test(m)),
      range:   errs.some(m => /range|min|integer bounds/.test(m)),
      choices: errs.some(m => /choices/.test(m)),
    };
    tr.querySelectorAll('[data-field]').forEach(inp => inp.classList.toggle('invalid', row.enabled && !!bad[inp.dataset.field]));

    if (!row.enabled)
    {
      cell.appendChild(el('span', {class: 'param-status info', text: 'Not imported'}));
      return;
    }

    const st = statusOf(issues);
    if (st.cls === 'error') nErrors++;
    cell.appendChild(el('span', {class: `param-status ${st.cls}`, text: st.text,
      title: issues.map(([l, m]) => `${l}: ${m}`).join('\n') || 'Complete'}));
    if (issues.length > 1)
      cell.appendChild(el('span', {class: 'param-status-more', text: `+${issues.length - 1} note${issues.length > 2 ? 's' : ''} (hover)`}));
  });

  const n = activeRows().length;
  const status = document.getElementById('import-params-status');
  status.textContent = nErrors
    ? `${nErrors} row${nErrors > 1 ? 's' : ''} to complete or uncheck`
    : (n ? 'Ready to import' : 'No parameter selected');
  status.className = 'import-params-status ' + (nErrors ? 'error' : 'ok');

  document.getElementById('btn-import-confirm').textContent =
    n ? `Import with ${n} parameter${n > 1 ? 's' : ''}` : 'Import without parameters';

  renderOverrides();
  return nErrors;
}

// ------------------------------------------------------------
function showParamsStep()
{
  setImportStep('params');

  const nAnnotated = importState.rows.filter(r => r.annotated).length;
  const nAdded = importState.rows.length - nAnnotated;
  const files = importState.filesScanned || [];
  document.getElementById('import-params-summary').textContent =
    `${nAnnotated} @explore annotation${nAnnotated > 1 ? 's' : ''} found in ${files.length} script${files.length > 1 ? 's' : ''}` +
    (files.length ? ` (${files.join(', ')})` : '') +
    (nAdded ? `, ${nAdded} variable${nAdded > 1 ? 's' : ''} drawn at random in draw() added` : '') +
    '. Complete or uncheck the rows in red, then import. Hover a status to see all its notes.';

  document.getElementById('import-params-error').hidden = true;
  fillList(document.getElementById('import-params-notes-list'), importState.scanWarnings);
  document.getElementById('import-params-notes').hidden = importState.scanWarnings.length === 0;

  renderParamsTable();
}

// ------------------------------------------------------------
function handleAddCandidate(e)
{
  const i = e.target.value;
  if (i === '') return;
  const added = i === '*' ? importState.candidates.splice(0) : importState.candidates.splice(+i, 1);
  for (const candidate of added)
  {
    candidate.enabled = true;
    importState.rows.push(candidate);
  }
  renderParamsTable();

  const lastRow = document.querySelector('#import-params-table tbody tr:last-child');
  lastRow?.scrollIntoView({block: 'nearest'});
  lastRow?.querySelector('input[type="text"]')?.focus();
}

// ------------------------------------------------------------
// Step 2 -> 3 : import with the validated parameters
async function handleImportConfirm()
{
  const errorBox = document.getElementById('import-params-error');
  const confirmBtn = document.getElementById('btn-import-confirm');
  errorBox.hidden = true;

  if (updateParamStatuses() > 0)
  {
    const status = document.getElementById('import-params-status');
    status.textContent = 'Complete or uncheck the rows in red to continue';
    document.querySelector('#import-params-table input.invalid')?.scrollIntoView({block: 'nearest'});
    return;
  }

  const values = getImportFormValues();
  const label = confirmBtn.textContent;
  confirmBtn.disabled = true;
  confirmBtn.textContent = 'Importing…';

  try
  {
    const response = await fetch('/projects/import', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        ...values,
        parameters: importState.rows.filter(r => !isIgnoredRow(r)),
        neutralize: overridesToNeutralize(),
      }),
    });
    const data = await response.json();
    if (data.status !== 'ok')
      throw new Error(data.message || "import failed");

    showImportResults(data);
    refreshGallery();
  }
  catch (e)
  {
    errorBox.textContent = e.message;
    errorBox.hidden = false;
  }
  finally
  {
    confirmBtn.disabled = false;
    confirmBtn.textContent = label;
  }
}

// ------------------------------------------------------------
function initImportModal()
{
  const modal = document.getElementById('import-modal');

  document.getElementById('btn-import').addEventListener('click', () => {
    resetImportModal();
    modal.showModal();
  });

  document.getElementById('btn-import-cancel').addEventListener('click', () => {
    modal.close();
  });

  document.getElementById('btn-import-done').addEventListener('click', () => {
    modal.close();
  });

  document.getElementById('btn-import-back').addEventListener('click', () => setImportStep('form'));
  document.getElementById('btn-import-confirm').addEventListener('click', handleImportConfirm);
  document.getElementById('import-params-add').addEventListener('change', handleAddCandidate);

  document.getElementById('import-form').addEventListener('submit', handleImportSubmit);
  document.getElementById('import-source-path').addEventListener('blur', scanSourceFolder);
}

// ------------------------------------------------------------
function init()
{
  refreshGallery();
  initImportModal();
}

document.addEventListener('DOMContentLoaded', init);
