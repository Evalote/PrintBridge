// The page with quick code labels (_labels.html). Loaded before the script in
// admin.html, whose render() calls renderLabels with fresh data.

const LABELS_ON_A_PAGE = { small: 10, medium: 4, large: 1 };
let labelIds = null;  // the selected printers; null until the first list has arrived

const usableCodes = printers => new Set(printers.filter(p => p.code_status === 'active').map(p => p.id));

// Starts with the printers that the filters on the Printers page show.
function openLabels() {
  labelIds = usableCodes(filteredPrinters());
  showPage('labels');
  renderLabels();
}

function selectLabel(checkbox) {
  if (checkbox.checked) labelIds.add(Number(checkbox.value));
  else labelIds.delete(Number(checkbox.value));
  renderLabels();
}

function selectAllLabels() {
  const all = printersCache.every(p => labelIds.has(p.id));
  labelIds = new Set(all ? [] : printersCache.map(p => p.id));
  renderLabels();
}

function labelHtml(p, address) {
  return `
    <div class="label">
      <div class="label-name">${escapeHtml(p.name)}</div>
      ${p.location ? `<div class="label-location">${escapeHtml(p.location)}</div>` : ''}
      <div class="label-code mono">${escapeHtml(p.quick_code)}</div>
      <div class="label-help">To add this printer, open PrintBridge on your computer and type this code.</div>
      ${address ? `<div class="label-help">Server: <strong>${escapeHtml(address)}</strong></div>` : ''}
      ${p.code_expires_at !== null ? `<div class="label-help">Code valid through ${codeEndDate(p)}</div>` : ''}
    </div>`;
}

function renderLabels() {
  labelIds ??= usableCodes(printersCache);
  const addressField = document.getElementById('labels-address');
  if (!addressField.filled) {
    addressField.value = serverAddress();
    addressField.filled = true;
  }

  const list = document.getElementById('labels-printers');
  const listHtml = printersCache.map(p => `
    <label class="check"><input type="checkbox" value="${p.id}">
      <span>${escapeHtml(p.name)}${{ expired: '<span class="note warn">The code has expired</span>',
        used_up: '<span class="note warn">The code has reached its limit</span>' }[p.code_status] || ''}</span></label>`).join('');
  // Redrawing takes the focus from a checkbox, so only do it when something changed.
  if (list.drawn !== listHtml) list.innerHTML = list.drawn = listHtml;
  list.querySelectorAll('input').forEach(box => { box.checked = labelIds.has(Number(box.value)); });

  const size = fieldValue('labels-size'), address = addressField.value.trim();
  const labels = printersCache.filter(p => labelIds.has(p.id)).map(p => labelHtml(p, address));
  const pages = [];
  for (let i = 0; i < labels.length; i += LABELS_ON_A_PAGE[size]) pages.push(labels.slice(i, i + LABELS_ON_A_PAGE[size]));
  document.getElementById('labels-sheets').innerHTML =
    pages.map(page => `<div class="label-sheet ${size}">${page.join('')}</div>`).join('');

  setText('labels-summary', labels.length ? `${plural(labels.length, 'label')} on ${plural(pages.length, 'page')}`
    : printersCache.length ? 'Select at least one printer.' : 'Add a printer first. Each printer gets a quick code.');
  setText('labels-all', labels.length && labels.length === printersCache.length ? 'Select none' : 'Select all');
  show('labels-all', printersCache.length > 0);
  document.getElementById('labels-print').disabled = labels.length === 0;
}
