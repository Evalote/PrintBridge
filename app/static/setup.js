// The setup guide (_setup.html), only loaded while it is open. Loaded before the
// script in admin.html, whose render() calls renderSetup with fresh data.

let setupClosed = false;

function setStep(id, state) {
  const step = document.getElementById(id);
  step.dataset.state = state;
  if (state === 'current') step.setAttribute('aria-current', 'step');
  else step.removeAttribute('aria-current');
}

// Redrawing takes the focus from a button, so only do it when something changed.
function setHtml(id, html) {
  const element = document.getElementById(id);
  if (element.drawn !== html) element.innerHTML = element.drawn = html;
}

function renderSetup() {
  const account = document.getElementById('setup-account').dataset.state === 'done';
  const printer = printersCache[0];
  const computer = devicesCache.find(d => d.status === 'active');
  const steps = [account, Boolean(printer), Boolean(computer)];
  // Without an account, anyone could follow the rest, so that comes first.
  const current = steps.indexOf(false);
  ['setup-account', 'setup-printer', 'setup-computer'].forEach((id, i) =>
    setStep(id, steps[i] ? 'done' : i === current ? 'current' : 'next'));
  const complete = current === -1;
  setText('setup-progress', complete ? 'All steps are completed' : `Step ${current + 1} of 3`);
  show('setup-complete', complete);
  if (account) show('setup-close', !complete);
  if (complete && !setupClosed) {
    setupClosed = true;  // stays on the screen, but is gone the next time
    saveSetupClosed().then(ok => { setupClosed = ok; });
  }

  setText('setup-computer-name', computer?.name);
  if (!printer) return;
  setHtml('setup-printers', printersCache.slice(0, 3).map(p => `
    <div class="setup-printer"><span class="item-icon">${icon('printer')}</span>
      <div><strong>${escapeHtml(p.name)}</strong><div class="note">${escapeHtml(p.printer_uri)}</div>${labelDriverNote(p)}
        ${p.status === 'offline' ? `<div class="note warn">${icon('alert-triangle')} The printer did not respond. Verify that it is on and that the address is correct.</div>` : ''}</div>
      ${printerStatusHtml(p)}</div>`).join('')
    + (printersCache.length > 3 ? `<p class="hint">${printersCache.length - 3} more on the Printers page</p>` : ''));
  setHtml('setup-code', `<button class="code-chip mono" onclick="copyCode('${printer.quick_code}', this)" title="Click to copy"><span class="copy-label">${printer.quick_code}</span>${icon('copy')}</button>
    <span class="muted">${escapeHtml(printer.name)}</span>`);
  setText('setup-command', `chmod +x printbridge-client-*\nsudo ./printbridge-client-* --server ${serverAddress()} --code ${printer.quick_code}`);
  const elsewhere = currentAddress() || SETTINGS.public_url;
  show('setup-address-note', !elsewhere);
  setText('setup-address-note', NETWORK_ADDRESS
    ? "This address was detected automatically. If the app cannot connect, verify the server's IP address and allow this port in its firewall."
    : `${location.hostname} only works on the server itself. In the app, replace it with the server's IP address, such as 192.168.1.10.`);
}

function showStepError(form, text) {
  const error = form.querySelector('.error');
  error.textContent = text;
  error.hidden = !text;
}

async function createFirstAccount(e) {
  e.preventDefault();
  const form = e.target, button = form.querySelector('button');
  const username = fieldValue('setup-username').trim(), password = fieldValue('setup-password');
  showStepError(form, '');
  if (password !== fieldValue('setup-password-again')) return showStepError(form, 'The passwords do not match.');
  const post = (url, body) => fetch(url, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body) });
  button.disabled = true;
  try {
    const res = await post('/api/users', { username, password, email: fieldValue('setup-email').trim(), role: 'admin' });
    if (!res.ok) {
      showStepError(form, (await res.json().catch(() => ({}))).detail || 'The account could not be created. Try again.');
      button.disabled = false;
      return;
    }
    await post('/auth/login/local', { username, password });
    window.location.reload();  // signed in now, or sent to the sign-in page if that failed
  } catch (error) {
    showStepError(form, 'The server could not be reached.');
    button.disabled = false;
  }
}

async function addFirstPrinter(e) {
  e.preventDefault();
  const form = e.target, button = form.querySelector('button');
  showStepError(form, '');
  button.disabled = true;
  const error = await createPrinter({
    name: fieldValue('setup-name').trim(), printer_uri: fieldValue('setup-uri').trim(),
    location: fieldValue('setup-location').trim(), kind: fieldValue('setup-kind') });
  button.disabled = false;
  if (error) return showStepError(form, error);
  form.reset();
  refreshAll();
}

async function saveSetupClosed() {
  try {
    return (await fetch('/api/settings', {
      method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ setup_guide: false }) })).ok;
  } catch (error) {
    return false;
  }
}

async function closeSetup() {
  if (await saveSetupClosed()) window.location.href = '/';
  else alert('The setup guide could not be closed. Try again.');
}
