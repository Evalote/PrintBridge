// The System settings page (_settings.html). Only admins get this file's page;
// SETTINGS, show, setText and the date helpers come from admin.html.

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
    if (!res.ok) {
      showResult(result, false, typeof answer.detail === 'string' ? answer.detail
        : answer.detail?.[0]?.msg || 'Something went wrong. Try again.');
      return false;
    }
    SETTINGS = answer;
    showSettings();
    showResult(result, true, 'Saved');
    return true;
  } catch (error) {
    showResult(result, false, "Can't reach the server.");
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
  if (await sendSettings(e.target.querySelector('.result'), 'PATCH', '/api/settings', values)) {
    if ('update_check' in values) checkForUpdates();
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
  if (!confirm('Turn off email? The mail server and its password are removed. Nobody can reset their own password, and no alerts are sent.')) return;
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

function useThisAddress() {
  document.getElementById('public-url').value = location.origin;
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
    showResult(document.getElementById('logo-result'), false, "The browser can't open this picture. Try a PNG or JPG.");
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
    showResult(result, res.ok, res.ok ? 'Sent. Check that it arrived.'
      : (await res.json().catch(() => ({}))).detail || 'Something went wrong. Try again.');
  } catch (error) {
    showResult(result, false, "Can't reach the server.");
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
  setText('update-badge-text', `Version ${update.latest} is out`);
  setText('update-text', `This server runs version ${SERVER_VERSION}. ` + ({
    available: `Version ${update.latest} is out.`,
    current: "That's the newest one.",
    failed: "It couldn't reach GitHub to look for a newer one.",
  }[update.state] || ''));
}

// The parts of the page that depend on what is saved.
function showSettings() {
  const { mail, logo_version: logo, password_min_length: shortest } = SETTINGS;
  const working = mail.state === 'on' || mail.state === 'no_links';
  document.getElementById('mail-badge').className = `badge ${working ? 'online' : ''}`;
  document.querySelector('#mail-badge > :last-child').textContent = working ? 'Set up' : 'Not set up';
  show('mail-test', working);
  show('alerts-need-mail', !working);
  if (document.getElementById('mail-form')) {
    show('mail-remove', working);
    document.querySelector('#mail-form [name=password]').placeholder = mail.password_saved ? 'Saved. Empty keeps it' : '';
  }
  document.getElementById('users-email-hint').hidden = mail.state === 'on';
  setText('users-email-hint-text', working
    ? "People can't reset their own password until this server's address is set."
    : "People can't reset their own password until email is set up. An admin can set a new one with the pencil button.");
  const preview = document.getElementById('logo-preview');
  preview.hidden = !logo;
  if (logo) preview.src = `/branding/logo.png?v=${logo}`;
  show('logo-remove', Boolean(logo));
  document.getElementById('lu-password').placeholder = `At least ${shortest} characters`;
}

showSettings();
showMailPort();
showAlertAddresses();
checkForUpdates();
