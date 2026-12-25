// Importing a printer list (_import.html). Only admins get this file; show,
// setText, plural, escapeHtml and the printer types come from admin.html.
// Everything here comes from a spreadsheet, so it is escaped, and handlers read
// it from this list or from the fields.
let importedPrinters = [];

const IMPORT_FIELDS = [['name', 'Name', 200], ['building', 'Building', 100], ['floor', 'Floor', 100],
  ['location', 'Room or area', 200], ['printer_uri', 'Address', 300]];

function goImportPrinters() {
  showPage('printers');
  setTimeout(() => {
    document.getElementById('import-printers').scrollIntoView({ block: 'nearest' });
    document.getElementById('import-file').focus();
  }, 50);
}

function closeImport() {
  importedPrinters = [];
  for (const id of ['import-error', 'import-summary', 'import-results']) show(id, false);
  setText('import-file-name', 'Drop a spreadsheet here, or click to browse');
}

async function importFile(file) {
  if (!file) return;
  closeImport();
  setText('import-file-name', `Reading ${file.name}…`);
  const body = new FormData();
  body.append('file', file);
  try {
    const res = await fetch('/api/printers/import/preview', { method: 'POST', body });
    const answer = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof answer.detail === 'string' ? answer.detail : `The file could not be read. The server answered ${res.status}.`);
    importedPrinters = answer.printers.map(p => ({ ...p, selected: !p.problems.length }));
    showImported(answer.ignored);
  } catch (error) {
    // A file the browser can't send and a lost connection look the same here.
    setText('import-error', error instanceof TypeError ? "The upload didn't finish. Check the connection and that the file isn't open elsewhere, and try again." : error.message);
    show('import-error', true);
  }
  setText('import-file-name', file.name);
}

function showImported(ignored) {
  const count = importedPrinters.length, known = importedPrinters.filter(p => p.added_as).length;
  const wrong = importedPrinters.filter(p => !p.added_as && p.problems.length).length;
  setText('import-summary', [
    `Found ${plural(count, 'printer')}${known === count ? ', all of them already added' : known ? `, ${known.toLocaleString()} of them already added` : ''}.`,
    wrong ? `${plural(wrong, 'printer')} can't be added as listed. Correct ${wrong === 1 ? 'it' : 'them'} below, or leave ${wrong === 1 ? 'it' : 'them'} out.` : '',
    ignored.length ? `Columns that aren't used: ${ignored.slice(0, 6).join(', ')}${ignored.length > 6 ? ` and ${ignored.length - 6} more` : ''}.` : '',
  ].filter(Boolean).join(' '));
  show('import-summary', true);
  drawImported();
  show('import-results', true);
}

function drawImported() {
  document.querySelector('#import-table tbody').innerHTML = importedPrinters.map(importedRowHtml).join('');
  showImportCount();
}

function importedRowHtml(p, i) {
  if (p.added_as) return `
    <tr>
      <td></td>
      <td><strong>${escapeHtml(p.added_as)}</strong></td>
      <td>${escapeHtml(p.building) || '—'}</td><td>${escapeHtml(p.floor) || '—'}</td><td>${escapeHtml(p.location) || '—'}</td>
      <td>${p.printer_uri ? `<span class="tag mono">${escapeHtml(p.printer_uri)}</span>` : '—'}</td>
      <td colspan="2"><span class="badge online">${icon('check')} ${p.just_added ? 'Added' : 'Already added'}</span></td>
    </tr>`;
  const label = field => escapeAttr(`${field} for row ${p.row}`);
  const note = (text, kind) => `<div class="note ${kind}">${icon('alert-triangle')} ${escapeHtml(text)}</div>`;
  const notes = p.problems.map(text => note(text, 'error')).join('') + p.warnings.map(text => note(text, 'warn')).join('');
  const drivers = driversCache.map(d => `<option value="${d.id}" ${d.id === p.driver_id ? 'selected' : ''}>${escapeHtml(d.name)}</option>`);
  return `
    <tr data-index="${i}">
      <td><input type="checkbox" data-field="selected" ${p.selected ? 'checked' : ''} aria-label="${label('Add printer')}"></td>
      ${IMPORT_FIELDS.map(([field, text, limit]) => `<td class="import-${field}"><input data-field="${field}" value="${escapeAttr(p[field])}" maxlength="${limit}" aria-label="${label(text)}"></td>`).join('')}
      <td><select data-field="kind" aria-label="${label('Type')}">${kindOptionsHtml(p.kind)}</select></td>
      <td><select data-field="driver_id" aria-label="${label('Driver')}"><option value="">No driver assigned</option>${drivers.join('')}</select></td>
    </tr>${notes ? `<tr class="import-notes"><td></td><td colspan="7">${notes}</td></tr>` : ''}`;
}

function editImported(e) {
  const field = e.target, row = field.closest('tr'), p = importedPrinters[row.dataset.index];
  const name = field.dataset.field;
  if (name === 'driver_id') {
    p.driver_id = field.value ? Number(field.value) : null;
    p.driver_model = null;
  } else {
    p[name] = field.type === 'checkbox' ? field.checked : field.value;
  }
  // Someone who corrects a printer wants to add it.
  if (name !== 'selected' && !p.selected) {
    p.selected = row.querySelector('[data-field=selected]').checked = true;
  }
  showImportCount();
}

function selectAllImported(selected) {
  importedPrinters.forEach(p => { p.selected = selected; });
  document.querySelectorAll('#import-table [data-field=selected]').forEach(box => { box.checked = selected; });
  showImportCount();
}

const waitingImports = () => importedPrinters.filter(p => !p.added_as);

function showImportCount() {
  const waiting = waitingImports(), count = waiting.filter(p => p.selected).length;
  const all = document.getElementById('import-all'), button = document.getElementById('import-add');
  all.checked = count > 0 && count === waiting.length;
  all.indeterminate = count > 0 && count < waiting.length;
  all.hidden = button.hidden = !waiting.length;
  button.disabled = !count;
  button.querySelector('span').textContent = count ? `Add ${plural(count, 'printer')}` : 'Add printers';
}

async function addImportedPrinters(e) {
  e.preventDefault();
  const chosen = waitingImports().filter(p => p.selected), results = document.getElementById('import-results');
  results.inert = true;
  document.querySelector('#import-add span').textContent = 'Adding…';
  show('import-error', false);
  try {
    const res = await fetch('/api/printers/import', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ printers: chosen.map(p => ({
        name: p.name.trim(), building: p.building.trim(), floor: p.floor.trim(), location: p.location.trim(),
        printer_uri: p.printer_uri.trim(), kind: p.kind, driver_id: p.driver_id, driver_model: p.driver_model })) })
    });
    if (!res.ok) throw new Error(`The printers could not be added. The server answered ${res.status}.`);
    const answer = await res.json();
    answer.results.forEach(({ error }, i) => {
      const p = chosen[i];
      p.warnings = [];
      p.problems = error ? [error] : [];
      if (!error) Object.assign(p, { added_as: p.name.trim(), just_added: true });
    });
    const failed = answer.results.filter(r => r.error).length, added = chosen.length - failed;
    setText('import-summary', [
      added ? `Added ${plural(added, 'printer')}. The quick codes are in the list of printers above.` : '',
      failed ? `${plural(failed, 'printer')} couldn't be added. The reason is below each one.` : '',
    ].filter(Boolean).join(' '));
  } catch (error) {
    setText('import-error', error instanceof TypeError
      ? 'The server could not be reached. Look at the list of printers before you try again: some may have been added.' : error.message);
    show('import-error', true);
  }
  results.inert = false;
  drawImported();
  refreshAll();
}

const importDrop = document.getElementById('import-drop');
for (const [event, over] of [['dragover', true], ['dragleave', false], ['drop', false]]) {
  importDrop.addEventListener(event, e => {
    if (event !== 'dragleave') e.preventDefault();  // or the browser opens the file itself
    importDrop.classList.toggle('over', over);
  });
}
importDrop.addEventListener('drop', e => importFile(e.dataTransfer.files[0]));
