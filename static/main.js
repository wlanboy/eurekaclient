// Offene Log-Streams pro Client, damit sie beim Zuklappen und Neuladen abgebrochen werden
const logStreams = new Map();

function stopLogStream(name) {
  const controller = logStreams.get(name);
  if (controller) {
    controller.abort();
    logStreams.delete(name);
  }
}

function stopAllLogStreams() {
  for (const name of [...logStreams.keys()]) {
    stopLogStream(name);
  }
}

function button(label, onClick, className) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.textContent = label;
  if (className) btn.className = className;
  btn.addEventListener('click', onClick);
  return btn;
}

async function errorDetail(res, fallback) {
  try {
    const data = await res.json();
    if (typeof data.detail === 'string') return data.detail;
    if (Array.isArray(data.detail)) {
      return data.detail.map(d => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('\n');
    }
  } catch (_) {
    // Antwort ohne JSON-Body
  }
  return fallback;
}

async function loadClients() {
  stopAllLogStreams();
  const res = await fetch('/clients');
  const clients = await res.json();
  const list = document.getElementById('client-list');
  list.replaceChildren();

  clients.forEach(client => {
    const name = client.serviceName;
    const li = document.createElement('li');

    const title = document.createElement('strong');
    title.textContent = name;
    const status = document.createTextNode(client.running ? ' - 🟢 läuft' : ' - 🔴 gestoppt');
    const label = document.createElement('span');
    label.append(title, status);

    const actions = document.createElement('div');
    actions.append(
      button('Start', () => clientAction(name, 'start', 'POST', 'Starten')),
      button('Stop', () => clientAction(name, 'stop', 'POST', 'Stoppen'), 'stop'),
      button('Löschen', () => clientAction(name, '', 'DELETE', 'Löschen')),
      button('Show Logs', () => toggleLogs(name, logViewer)),
    );

    li.append(label, actions);
    const logViewer = createLogViewer();
    list.append(li, logViewer);
  });
}

async function clientAction(name, action, method, verb) {
  const url = action ? `/clients/${encodeURIComponent(name)}/${action}` : `/clients/${encodeURIComponent(name)}`;
  try {
    const res = await fetch(url, { method });
    if (res.status === 202) {
      const data = await res.json();
      alert(`ℹ️ ${data.message}`);
    } else if (!res.ok) {
      alert(`⚠️ ${await errorDetail(res, `Fehler beim ${verb} von ${name}`)}`);
    }
  } catch (err) {
    alert(`❌ Netzwerkfehler beim ${verb} von ${name}`);
  } finally {
    loadClients();
  }
}

function createLogViewer() {
  const logDiv = document.createElement('div');
  logDiv.className = 'log-viewer';
  logDiv.style.display = 'none';
  const pre = document.createElement('pre');
  const code = document.createElement('code');
  pre.append(code);
  logDiv.append(pre);
  return logDiv;
}

async function showLogs(name, logDiv) {
  stopLogStream(name);
  const controller = new AbortController();
  logStreams.set(name, controller);

  const logContent = logDiv.querySelector('code');
  logContent.textContent = 'Logs werden geladen...';

  try {
    const res = await fetch(`/clients/${encodeURIComponent(name)}/logs`, { signal: controller.signal });
    if (!res.ok) {
      logContent.textContent = await errorDetail(res, 'Logs konnten nicht geladen werden.');
      return;
    }
    logContent.textContent = '';
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      logContent.textContent += decoder.decode(value, { stream: true });
      logDiv.scrollTop = logDiv.scrollHeight;
    }
  } catch (err) {
    if (err.name !== 'AbortError') {
      logContent.textContent += '\n❌ Log-Stream unterbrochen.';
    }
  } finally {
    if (logStreams.get(name) === controller) logStreams.delete(name);
  }
}

function toggleLogs(name, logDiv) {
  if (logDiv.style.display === 'block') {
    logDiv.style.display = 'none';
    stopLogStream(name);
  } else {
    logDiv.style.display = 'block';
    showLogs(name, logDiv);
  }
}

document.getElementById('add-form').onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  const data = Object.fromEntries(new FormData(form));
  data.httpPort = parseInt(data.httpPort, 10);
  data.securePort = parseInt(data.securePort, 10);
  data.sslPreferred = form.elements.sslPreferred.checked;
  data.leaseInfo = {
    renewalIntervalInSecs: 30,
    durationInSecs: 90
  };
  try {
    const res = await fetch('/clients', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data)
    });
    if (!res.ok) {
      alert(`⚠️ ${await errorDetail(res, 'Client konnte nicht angelegt werden.')}`);
      return;
    }
    form.reset();
  } catch (err) {
    alert('❌ Netzwerkfehler beim Anlegen des Clients');
  }
  loadClients();
};

document.getElementById('theme-switch').addEventListener('change', (e) => {
  document.body.classList.toggle('dark', e.target.checked);
});

loadClients();
