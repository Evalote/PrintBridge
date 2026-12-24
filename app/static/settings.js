// The System settings page (_settings.html). Only admins get this file's page;
// SETTINGS, show, setText, currentAddress and the date helpers come from admin.html.

function showResult(element, ok, text) {
  element.className = `result ${ok ? 'success' : 'error'}`;
  element.textContent = text;
  element.hidden = false;
}

// Sends a change and shows the outcome in `result`. True if it was saved.
async function sendSettings(result, method, url, body) {
  result.hidden = true;
  try {
    const isFile = body instanceof FormData;
    const res = await fetch(url, {
      method, body: isFile || !body ? body : JSON.stringify(body),
      headers: isFile || !body ? {} : {'Content-Type': 'application/json'},
    });
    const answer = await res.json().catch(() => ({}));
    result.dataset.status = res.status;
    if (!res.ok) {
      showResult(result, false, typeof answer.detail === 'string' ? answer.detail
        : answer.detail?.[0]?.msg || 'The request could not be completed. Try again.');
      return false;
    }
    SETTINGS = answer;
    showSettings();
    showResult(result, true, 'Saved');
    return true;
  } catch (error) {
    showResult(result, false, 'The server could not be reached.');
    return false;
  }
}

function formValues(form) {
  const values = {};
  for (const field of form.elements) {
    if (!field.name || field.disabled) continue;
    values[field.name] = field.type === 'checkbox' ? field.checked
      : field.type === 'number' ? (field.value === '' ? null : Number(field.value)) : field.value;
  }
  return values;
}

async function saveSettings(e) {
  e.preventDefault();
  const values = formValues(e.target);
  if (values.public_url === '') values.public_url = currentAddress();
  if (await sendSettings(e.target.querySelector('.result'), 'PATCH', '/api/settings', values)) {
    if ('update_check' in values) checkForUpdates();
    if ('public_url' in values) showAddress();
    render();  // dates may look different now
  }
}

async function saveMail(e) {
  e.preventDefault();
  const form = e.target;
  if (await sendSettings(form.querySelector('.result'), 'PUT', '/api/settings/mail', formValues(form))) {
    for (const name of ['host', 'port', 'username', 'sender']) form.elements[name].value = SETTINGS.mail[name];
    form.elements.password.value = '';
    showMailPort();
  }
}

async function removeMail() {
  if (!confirm('Disable outgoing email? The mail server settings and password will be deleted. Password reset by email and printer alerts will stop working.')) return;
  const form = document.getElementById('mail-form');
  if (await sendSettings(form.querySelector('.result'), 'DELETE', '/api/settings/mail')) {
    for (const name of ['host', 'port', 'username', 'password', 'sender']) form.elements[name].value = '';
  }
}

function showMailPort() {
  const form = document.getElementById('mail-form');
  if (!form) return;
  const usual = { starttls: '587', ssl: '465', none: '25' };
  const port = form.elements.port;
  // Follow the encryption, unless someone chose an unusual port.
  if (Object.values(usual).includes(port.value)) port.value = usual[form.elements.security.value];
  port.placeholder = usual[form.elements.security.value];
}

function showAlertAddresses() {
  show('alerts-addresses', document.querySelector('[name=alerts_to]').value === 'addresses');
}

// The server address starts as the one an admin uses. The browser sends it,
// because the server can't trust the address in a request (see mailer.public_url).
async function setDefaultAddress() {
  const field = document.getElementById('public-url');
  if (!SETTINGS.public_url && currentAddress() && !field.matches(':disabled')) {
    await sendSettings(field.form.querySelector('.result'), 'PATCH', '/api/settings', { public_url: currentAddress() });
    field.form.querySelector('.result').hidden = true;
  }
  showAddress();
}

function showAddress() {
  const field = document.getElementById('public-url');
  field.value = SETTINGS.public_url;
  show('local-address', !SETTINGS.public_url && !field.matches(':disabled'));
}

// Where this console answers HTTPS: the same port, so 80 has to be written out.
function httpsAddress() {
  const first = SETTINGS.https.addresses[0];
  const host = currentAddress() || !first ? location.hostname : first.includes(':') ? `[${first}]` : first;
  return `https://${host}:${location.port || (location.protocol === 'https:' ? 443 : 80)}`;
}

async function saveHttps(e) {
  e.preventDefault();
  const result = e.target.querySelector('.result');
  const values = formValues(e.target);
  let saved = await sendSettings(result, 'PUT', '/api/settings/https', values);
  if (!saved && result.dataset.status === '409' && SETTINGS.https.available
      && confirm(`${result.textContent}\n\nMake a new certificate?`)) {
    saved = await sendSettings(result, 'PUT', '/api/settings/https', { ...values, replace: true });
  }
  if (saved) e.target.elements.addresses.value = SETTINGS.https.addresses.join(', ');
}

async function saveHttpsRequired(e) {
  e.preventDefault();
  if (await sendSettings(e.target.querySelector('.result'), 'PUT', '/api/settings/https/required', formValues(e.target))) showAddress();
}

function showHttps() {
  const { on, set_by_environment: managed, required, fingerprint } = SETTINGS.https;
  const secure = location.protocol === 'https:';
  document.getElementById('https-badge').className = `badge ${on ? 'online' : ''}`;
  document.querySelector('#https-badge > :last-child').textContent = on ? 'On' : 'Off';
  show('https-on', on);
  show('https-install', !managed);
  show('https-open', !secure);
  show('https-opened', secure);
  show('https-first', !secure);
  const link = document.getElementById('https-link');
  link.href = link.textContent = httpsAddress();
  document.querySelector('#https-on [name=required]').disabled = !secure && !required;
  document.querySelector('#https-on form button').disabled = !secure && !required;
  const form = document.getElementById('https-form');
  if (!form) return;
  document.getElementById('https-button').textContent = on ? 'Save' : 'Turn on HTTPS';
  document.getElementById('https-button').classList.toggle('secondary', on);
  const field = form.elements.addresses;
  if (!field.value && (currentAddress() || SETTINGS.public_url || NETWORK_ADDRESS)) {
    field.value = new URL(serverAddress()).hostname.replace(/[[\]]/g, '');
  }
  show('https-fingerprint', on);
  document.querySelector('#https-fingerprint code').textContent = fingerprint;
}

// Any picture the browser can show becomes a small PNG, so emails stay small.
async function chooseLogo(input) {
  const file = input.files[0];
  input.value = '';
  if (!file) return;
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    const scale = Math.min(1, 480 / image.naturalWidth, 240 / image.naturalHeight);
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
    canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
    await saveLogo(await new Promise(resolve => canvas.toBlob(resolve, 'image/png')));
  } catch (error) {
    showResult(document.getElementById('logo-result'), false, "This file could not be read as an image. Upload a PNG or JPG file.");
  } finally {
    URL.revokeObjectURL(url);
  }
}

async function saveLogo(png) {
  const result = document.getElementById('logo-result');
  if (!png) return sendSettings(result, 'DELETE', '/api/settings/logo');
  const data = new FormData();
  data.append('file', png, 'logo.png');
  return sendSettings(result, 'PUT', '/api/settings/logo', data);
}

async function sendTestEmail(e) {
  e.preventDefault();
  const button = document.getElementById('email-test-button');
  const result = document.getElementById('email-test-result');
  button.disabled = true;
  result.hidden = true;
  try {
    const res = await fetch('/api/email/test', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({to: fieldValue('email-test-to')})
    });
    showResult(result, res.ok, res.ok ? 'Test email sent. Confirm that it was received.'
      : (await res.json().catch(() => ({}))).detail || 'The request could not be completed. Try again.');
  } catch (error) {
    showResult(result, false, 'The server could not be reached.');
  }
  button.disabled = false;
}

async function checkForUpdates() {
  let update;
  try {
    update = await getJson('/api/updates');
  } catch (error) {
    return;
  }
  show('update-badge', update.state === 'available');
  setText('update-badge-text', `Version ${update.latest} is available`);
  setText('update-text', `Installed version: ${SERVER_VERSION}. ` + ({
    available: `Version ${update.latest} is available.`,
    current: 'This is the latest version.',
    failed: 'GitHub could not be reached to check for updates.',
  }[update.state] || ''));
}

// The parts of the page that depend on what is saved.
function showSettings() {
  const { mail, logo_version: logo, password_min_length: shortest } = SETTINGS;
  const working = mail.state === 'on' || mail.state === 'no_links';
  document.getElementById('mail-badge').className = `badge ${working ? 'online' : ''}`;
  document.querySelector('#mail-badge > :last-child').textContent = working ? 'Configured' : 'Not configured';
  show('no-time-zone', !SETTINGS.time_zone);
  show('mail-test', working);
  show('alerts-need-mail', !working);
  if (document.getElementById('mail-form')) {
    show('mail-remove', working);
    document.querySelector('#mail-form [name=password]').placeholder = mail.password_saved ? 'Leave blank to keep current' : '';
  }
  document.getElementById('users-email-hint').hidden = mail.state === 'on';
  setText('users-email-hint-text', working
    ? 'Password reset by email is unavailable until the server address is set.'
    : 'Password reset by email is unavailable until outgoing email is configured. Administrators can set a new password with the pencil button.');
  const preview = document.getElementById('logo-preview');
  preview.hidden = !logo;
  if (logo) preview.src = `/branding/logo.png?v=${logo}`;
  show('logo-remove', Boolean(logo));
  document.getElementById('lu-password').placeholder = `At least ${shortest} characters`;
  showHttps();
}

showSettings();
showMailPort();
showAlertAddresses();
setDefaultAddress();
checkForUpdates();
