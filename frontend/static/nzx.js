/* NZX OS frontend — live uptime, live network, connected servers, processes page */
(() => {
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const fmtBytes = (b) => {
    if (b == null) return "—";
    if (b >= 1e9) return (b / 1e9).toFixed(2) + " GB";
    if (b >= 1e6) return (b / 1e6).toFixed(1) + " MB";
    if (b >= 1e3) return (b / 1e3).toFixed(0) + " KB";
    return b + " B";
  };
  const fmtNum = (n) => (n == null ? "—" : Number(n).toLocaleString());
  const numeric = (value) => {
    const n = Number(value);
    return Number.isFinite(n) ? n : 0;
  };
  const safeWebUrl = (value) => {
    try {
      const url = new URL(value);
      return url.protocol === "http:" || url.protocol === "https:" ? url.href : "#";
    } catch { return "#"; }
  };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtUptime = (s) => {
    if (s == null) return "—";
    s = Math.max(0, Math.floor(Number(s)));
    const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    return (d ? d + "d " : "") + (h || d ? String(h).padStart(2, "0") + ":" : "") + String(m).padStart(2, "0") + ":" + String(sec).padStart(2, "0");
  };
  const fmtRate = (kbps) => (kbps == null ? "—" : kbps >= 1024 ? (kbps / 1024).toFixed(2) + " Mbps" : Math.round(kbps) + " Kbps");

  let me = null;
  let current = "dashboard";
  let metrics = null;
  let metricsAt = 0;
  let servers = [];
  let apps = [];
  let sessions = [];
  let users = [];
  let apiOnline = false;
  const serverHistory = {};
  const titles = { dashboard: "Dashboard", metrics: "System Status", apps: "Applications", servers: "Servers", sessions: "Sessions", console: "Console", users: "Users", settings: "Settings", processes: "Processes" };

  const api = async (path, opts = {}) => {
    let r;
    try {
      r = await fetch(path, { ...opts, credentials: "same-origin", headers: { "Content-Type": "application/json", ...(opts.headers || {}) } });
      apiOnline = true;
      if (!ws || ws.readyState !== WebSocket.OPEN) setConnectionStatus("API Online", true);
    } catch (e) {
      apiOnline = false;
      setConnectionStatus("Offline", false);
      throw e;
    }
    if (r.status === 401) { showLogin(); throw new Error("unauthorized"); }
    const text = await r.text();
    let data = null; try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
    if (!r.ok) throw new Error(data?.detail || ("HTTP " + r.status));
    return data;
  };

  const toast = (msg) => {
    const t = $("#toast");
    t.textContent = msg;
    t.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => t.classList.add("hidden"), 2600);
  };

  let leaveView = null, generation = 0, serverTimer = null;
  const resetView = () => {
    generation++;
    leaveView?.();
    leaveView = null;
    if (logView) closeModal();
  };

  const showLogin = () => {
    resetView();
    closeModal();
    clearInterval(serverTimer);
    me = null;
    current = "dashboard";
    $("#views").innerHTML = "";
    $("#login-pass").value = "";
    const login = $("#login") || $("#login-screen");
    login?.classList.remove("hidden");
    $("#shell")?.classList.add("hidden");
    setConnectionStatus("Sign in", false);
    shouldReconnect = false;
    clearTimeout(reconnectTimer);
    if (ws) {
      ws.onclose = null;
      try { ws.close(); } catch {}
      ws = null;
    }
  };

  const setNavActive = () => $$("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === current));

  const nzxActionNotice = (msg) => {
    let n = $("#nzx-action-notice");
    if (!n) { n = document.createElement("div"); n.id = "nzx-action-notice"; document.body.appendChild(n); }
    n.textContent = msg;
    n.classList.add("show");
    clearTimeout(nzxActionNotice._t);
    nzxActionNotice._t = setTimeout(() => n.classList.remove("show"), 2200);
  };

  const downloadAgent = (id) => {
    window.open("/api/servers/" + encodeURIComponent(id) + "/agent", "_blank");
    nzxActionNotice("Server agent downloaded");
  };

  /* ---------- live uptime ticker (clock-skew safe) ---------- */
  const liveUptimeText = () => {
    const uptime = metrics?.uptime ?? metrics?.uptime_seconds;
    if (uptime == null) return "—";
    const extra = metricsAt ? Math.max(0, (Date.now() - metricsAt) / 1000) : 0;
    return fmtUptime(numeric(uptime) + extra);
  };
  setInterval(() => {
    const u = $("#uptime-live");
    if (u) u.textContent = liveUptimeText();
    const c = $("#clock");
    if (c) c.textContent = new Date().toLocaleTimeString();
  }, 1000);

  /* ---------- websocket ---------- */
  let ws = null;
  let reconnectTimer = null;
  let shouldReconnect = false;
  const setConnectionStatus = (text, connected) => {
    const conn = $("#conn");
    if (!conn) return;
    conn.textContent = text;
    conn.classList.toggle("online", connected);
    conn.classList.toggle("offline", !connected);
  };
  const connectWs = () => {
    shouldReconnect = true;
    clearTimeout(reconnectTimer);
    if (ws) {
      ws.onclose = null;
      try { ws.close(); } catch {}
    }
    setConnectionStatus("Connecting", false);
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const connection = new WebSocket(proto + "//" + location.host + "/ws/metrics");
    ws = connection;
    connection.onopen = () => setConnectionStatus("Live", true);
    connection.onmessage = (e) => {
      try {
        const m = JSON.parse(e.data);
        metrics = m.type === "metrics" ? m.data : m;
        metricsAt = Date.now();
        setConnectionStatus("Live", true);
        if (current === "dashboard" || current === "metrics") paintLive();
        if (current === "processes") paintProcesses();
      } catch {}
    };
    connection.onclose = (event) => {
      if (ws === connection) ws = null;
      if (event.code === 4401) {
        shouldReconnect = false;
        setConnectionStatus("Sign in", false);
        showLogin();
        return;
      }
      setConnectionStatus(apiOnline ? "API Online" : shouldReconnect ? "Reconnecting" : "Offline", apiOnline);
      if (shouldReconnect) reconnectTimer = setTimeout(connectWs, 3000);
    };
    connection.onerror = () => connection.close();
    if (apiOnline) setConnectionStatus("API Online", true);
  };

  /* ---------- live dashboard painting ---------- */
  const sparkPath = (arr, w = 280, h = 40) => {
    if (!arr || arr.length < 2) return "";
    const max = Math.max(...arr, 1);
    const step = w / (arr.length - 1);
    return arr.map((v, i) => (i ? "L" : "M") + (i * step).toFixed(1) + "," + (h - (v / max) * (h - 6) - 3).toFixed(1)).join(" ");
  };
  const paintServerGraphs = (data = metrics) => {
    const localHistory = Array.isArray(data?.history) ? data.history : [];
    $$("[data-server-cpu-graph]").forEach((path) => {
      const server = servers.find((item) => String(item.id) === path.dataset.serverCpuGraph);
      const history = server?.name === "local" ? localHistory.map((sample) => numeric(sample.cpu)) : (serverHistory[path.dataset.serverCpuGraph]?.cpu || []);
      path.setAttribute("d", sparkPath(history));
    });
    $$("[data-server-memory-graph]").forEach((path) => {
      const server = servers.find((item) => String(item.id) === path.dataset.serverMemoryGraph);
      const history = server?.name === "local" ? localHistory.map((sample) => numeric(sample.mem)) : (serverHistory[path.dataset.serverMemoryGraph]?.memory || []);
      path.setAttribute("d", sparkPath(history));
    });
  };
  const paintLive = () => {
    if (!metrics) return;
    const cpu = numeric(metrics.cpu?.percent ?? metrics.cpu);
    const ram = numeric(metrics.memory?.percent ?? metrics.ram_pct);
    const rootDisk = metrics.disks?.find((disk) => disk.mount === "/") || metrics.disks?.[0];
    const disk = numeric(metrics.disk_pct ?? rootDisk?.percent);
    const history = Array.isArray(metrics.history) ? metrics.history : [];
    const set = (id, val) => { const el = $(id); if (el) el.textContent = val; };
    set("#cpu-val", cpu.toFixed(1) + "%");
    set("#ram-val", ram.toFixed(1) + "%");
    set("#disk-val", disk.toFixed(1) + "%");
    set("#net-down", fmtRate(metrics.network?.download_kbps));
    set("#net-up", fmtRate(metrics.network?.upload_kbps));
    const cpuBar = $("#cpu-bar"); if (cpuBar) cpuBar.style.width = Math.min(100, Math.max(0, cpu)) + "%";
    const ramBar = $("#ram-bar"); if (ramBar) ramBar.style.width = Math.min(100, Math.max(0, ram)) + "%";
    const diskBar = $("#disk-bar"); if (diskBar) diskBar.style.width = Math.min(100, Math.max(0, disk)) + "%";
    const u = $("#uptime-live"); if (u) u.textContent = liveUptimeText();
    const cpuSpark = $("#cpu-spark"); if (cpuSpark) cpuSpark.setAttribute("d", sparkPath(history.map((sample) => numeric(sample.cpu))));
    const ramSpark = $("#ram-spark"); if (ramSpark) ramSpark.setAttribute("d", sparkPath(history.map((sample) => numeric(sample.ram_pct ?? sample.mem))));
    const downSpark = $("#net-down-spark"); if (downSpark) downSpark.setAttribute("d", sparkPath(history.map((sample) => numeric(sample.download_kbps))));
    const upSpark = $("#net-up-spark"); if (upSpark) upSpark.setAttribute("d", sparkPath(history.map((sample) => numeric(sample.upload_kbps))));

    const ptb = $("#procs-tbody");
    if (ptb) {
      const top = (metrics.processes_top || []).slice(0, 8);
      ptb.innerHTML = top.map((p) => `<tr><td>${esc(p.name)}</td>      <td>${numeric(p.cpu).toFixed(1)}%</td><td>${fmtBytes(p.rss)}</td></tr>`).join("") || `<tr><td colspan="3" class="muted">No processes</td></tr>`;
    }
    paintServerGraphs(metrics);
  };

  /* ---------- full processes page ---------- */
  const paintProcesses = () => {
    const tb = $("#all-procs-tbody");
    if (!tb || !metrics) return;
    const all = metrics.processes_top || [];
    $("#procs-count").textContent = all.length + " processes · sorted by RAM";
    tb.innerHTML = all.map((p) => `<tr>
      <td>${esc(p.name)}</td>
      <td style="color:var(--muted);font-family:ui-monospace,monospace">${p.pid ?? "—"}</td>
      <td style="font-variant-numeric:tabular-nums">${numeric(p.cpu).toFixed(1)}%</td>
      <td style="font-variant-numeric:tabular-nums;font-weight:600">${fmtBytes(p.rss)}</td>
    </tr>`).join("") || `<tr><td colspan="4" class="muted">No processes</td></tr>`;
  };

  /* ---------- modals ---------- */
  const modalError = () => {
    let error = $("#modal-error");
    if (!error) {
      error = document.createElement("p");
      error.id = "modal-error";
      error.className = "err";
      $("#modal-form").before(error);
    }
    return error;
  };

  const formDialog = (title, fields, onSubmit, submitLabel = "Save") => {
    $("#modal-title").textContent = title;
    modalError().textContent = "";
    $("#modal-form").innerHTML = fields.map((f) => {
      const label = `<label>${esc(f.label)}</label>`;
      let input;
      if (f.type === "select") {
        input = `<select name="${esc(f.name)}">` + f.options.map((o) => `<option value="${esc(o.value)}" ${String(o.value) === String(f.value ?? "") ? "selected" : ""}>${esc(o.label)}</option>`).join("") + `</select>`;
      } else if (f.type === "textarea") {
        input = `<textarea name="${esc(f.name)}" rows="3">${esc(f.value ?? "")}</textarea>`;
      } else {
        input = `<input name="${esc(f.name)}" type="${f.type || "text"}" value="${esc(f.value ?? "")}" placeholder="${esc(f.placeholder || "")}" ${f.required ? "required" : ""} />`;
      }
      return label + input;
    }).join("");
    $("#modal-ok").textContent = submitLabel;
    $("#modal").classList.remove("hidden");
    $("#modal-ok").onclick = async () => {
      const data = {};
      $$("#modal-form [name]").forEach((el) => { data[el.name] = el.value; });
      try {
        $("#modal-ok").disabled = true;
        await onSubmit(data);
        $("#modal").classList.add("hidden");
      } catch (e) {
        modalError().textContent = e.message;
      } finally {
        $("#modal-ok").disabled = false;
      }
    };
  };
  $("#modal-cancel").onclick = () => closeModal();
  $("#modal").onclick = (e) => { if (e.target.id === "modal") closeModal(); };

  window.__nzxDeleteServer = async (id) => {
    if (!confirm("Delete this server registration? Its agent will re-register on next report.")) return;
    try { await api("/api/servers/" + id, { method: "DELETE" }); toast("Server deleted"); await loadServers(); if (current === "servers") render(); }
    catch (e) { toast(e.message); }
  };

  window.__nzxDeleteApp = async (id) => {
    if (!confirm("Delete this app registration?")) return;
    try { await api("/api/apps/" + id, { method: "DELETE" }); toast("App deleted"); await loadApps(); if (current === "apps") render(); }
    catch (e) { toast(e.message); }
  };

  window.__nzxDeleteSession = async (id) => {
    if (!confirm("Delete this session?")) return;
    try { await api("/api/sessions/" + id, { method: "DELETE" }); toast("Session deleted"); sessionView?.refresh(); }
    catch (e) { toast(e.message); }
  };

  window.__nzxEditSession = (id) => {
    const session = sessions.find((item) => item.id === Number(id));
    if (!session) return;
    formDialog("Edit Session", [
      { name: "name", label: "Name", required: true, value: session.name },
      { name: "command", label: "Command", type: "textarea", required: true, value: session.command },
      { name: "workdir", label: "Working directory", value: session.workdir || "" },
      { name: "description", label: "Description", type: "textarea", value: session.description || "" },
      { name: "exit_command", label: "Run after exit (shell command, optional)", type: "textarea", value: session.exit_command || "", placeholder: "e.g. python3 /opt/jarvis/.venv/bin/python /path/to/sai_offline.py" },
    ], async (d) => {
      await api("/api/sessions/" + id, { method: "PATCH", body: JSON.stringify(d) });
      toast("Session updated");
      sessionView?.refresh();
    }, "Save");
  };

  const PERIOD = 5000;
  let logView = null;

  const closeModal = () => {
    logView?.stop();
    logView = null;
    $("#modal").classList.add("hidden");
    $("#modal").classList.remove("session-logs");
    $("#modal-form").onsubmit = null;
    $("#modal-form").innerHTML = "";
    $("#modal-ok").disabled = false;
    $("#modal-ok").onclick = null;
    $("#modal-cancel").textContent = "Cancel";
  };

  // Refresh only the current view. Skip ticks while a request is in flight.
  const watch = (read, show, fail) => {
    let running = false, stopped = false, queued = false;
    const refresh = async (force = false) => {
      if (stopped) return;
      if (running) { queued ||= force; return; }
      running = true;
      try {
        const result = await read();
        if (!stopped) show(result);
      } catch (e) {
        if (!stopped) fail(e);
      } finally {
        running = false;
        if (queued) { queued = false; refresh(); }
      }
    };
    const timer = setInterval(refresh, PERIOD);
    refresh();
    return { refresh: () => refresh(true), stop: () => { stopped = true; clearInterval(timer); } };
  };

  window.__nzxSessionLogs = id => {
    if (me?.role !== "admin") return;
    const session = sessions.find(item => item.id === Number(id));
    if (!session) return;
    closeModal();
    const path = "/api/sessions/" + session.id;
    $("#modal-title").textContent = "Session · " + session.name;
    modalError().textContent = "";
    $("#modal-form").innerHTML = `<div id="logs-status" class="muted">Loading logs…</div>
      <pre id="sess-term" class="term" tabindex="0" aria-label="Session output"></pre>
      <label for="sess-cmd">Send input</label>
      <input id="sess-cmd" placeholder="Type a command…" autocomplete="off" autocapitalize="off" spellcheck="false" />`;
    const term = $("#sess-term"), input = $("#sess-cmd"), status = $("#logs-status");
    const submit = $("#modal-ok");
    submit.textContent = "Send";
    $("#modal-cancel").textContent = "Close";
    $("#modal").classList.add("session-logs");
    $("#modal").classList.remove("hidden");
    const view = logView = watch(
      () => api(path + "/logs", { cache: "no-store", signal: AbortSignal.timeout(8000) }),
      result => {
        const value = result.logs || "";
        if (term.textContent !== value) {
          const follow = term.scrollHeight - term.clientHeight - term.scrollTop < 32;
          const offset = term.scrollTop;
          term.textContent = value;
          term.scrollTop = follow ? term.scrollHeight : offset;
        }
        status.textContent = "Updated " + new Date().toLocaleTimeString() + " · every 5s";
      },
      () => { status.textContent = "Logs unavailable · retrying in 5s"; }
    );
    submit.onclick = async () => {
      if (submit.disabled) return;
      const text = input.value;
      submit.disabled = true;
      modalError().textContent = "";
      try {
        await api(path + "/send", { method: "POST", body: JSON.stringify({ text, enter: true }) });
        if (logView !== view) return;
        if (input.value === text) input.value = "";
        view.refresh();
        input.focus();
      } catch (e) {
        if (logView === view) modalError().textContent = e.message;
      } finally {
        if (logView === view) submit.disabled = false;
      }
    };
    $("#modal-form").onsubmit = e => { e.preventDefault(); submit.click(); };
    input.focus();
  };

  let sessionView = null;
  const mountSessions = v => {
    const isAdmin = me?.role === "admin";
    v.innerHTML = `<div class="toolbar" id="session-tools">
      ${isAdmin ? `<button class="btn primary" id="add-session">+ Create Session</button>
        <button class="btn ghost" id="start-all-sess" disabled>Start All</button>` : ""}
      <span class="muted" id="session-status">Loading sessions…</span>
      </div><div class="grid cols-3" id="session-grid"></div>`;
    const grid = $("#session-grid"), status = $("#session-status"), start = $("#start-all-sess");
    let last = "", starting = false;
    const card = s => {
      const running = s.status === "running";
      const id = Number(s.id);
      return `<div class="card glass">
        <h3>${esc(s.name)}</h3>
        <div class="muted">${s.external ? "External tmux · Read only" : esc(s.description || s.tmux)}</div>
        ${s.exit_command ? '<div class="muted">Runs a notice command after exit</div>' : ""}
        <div style="margin-top:8px"><span class="status-dot ${running ? "run" : "stop"}"></span>${running ? "Running" : "Stopped"}</div>
        ${isAdmin && !s.external ? `<div class="session-buttons" data-id="${id}">
          <button class="btn ok" data-action="${running ? "restart" : "start"}">${running ? "Restart" : "Start"}</button>
          ${running ? '<button class="btn ghost" data-action="stop">Stop</button>' : ""}
          <button class="btn ghost" data-action="edit">Edit</button>
          <button class="btn ghost" data-action="logs">Logs / Send</button>
          <button class="btn danger" data-action="delete">Delete</button>
        </div>` : ""}</div>`;
    };
    const view = sessionView = watch(
      () => api("/api/sessions?include_external=true", { cache: "no-store", signal: AbortSignal.timeout(8000) }),
      rows => {
        if (!Array.isArray(rows)) throw new Error("Invalid sessions response");
        sessions = rows;
        const html = rows.map(card).join("") || '<div class="muted">No sessions.</div>';
        if (html !== last) { grid.innerHTML = html; last = html; }
        if (start) start.disabled = starting || !sessions.some(s => !s.external);
        status.textContent = "Updated " + new Date().toLocaleTimeString() + " · every 5s";
      },
      () => { status.textContent = "Sessions unavailable · retrying in 5s"; }
    );
    if (isAdmin) {
      $("#add-session").onclick = () => formDialog("Create Session", [
        { name: "name", label: "Name", required: true },
        { name: "command", label: "Command", type: "textarea", required: true },
        { name: "workdir", label: "Working directory" },
        { name: "description", label: "Description", type: "textarea" },
        { name: "exit_command", label: "Run after exit (shell command, optional)", type: "textarea", placeholder: "Runs when the main command exits; e.g. the S AI offline notice script" },
      ], async (d) => { await api("/api/sessions", { method: "POST", body: JSON.stringify(d) }); toast("Session created"); sessionView?.refresh(); }, "Create");
      start.onclick = async () => {
        starting = start.disabled = true;
        start.textContent = "Starting…";
        let ok = 0, fail = 0;
        for (const s of sessions.filter(s => !s.external)) {
          if (sessionView !== view) break;
          try { await api("/api/sessions/" + s.id + "/start", { method: "POST" }); ok++; }
          catch { fail++; }
        }
        starting = start.disabled = false;
        start.textContent = "Start All";
        nzxActionNotice(`Started ${ok} session(s)` + (fail ? `, ${fail} failed` : ""));
        view.refresh();
      };
      grid.onclick = async e => {
        const b = e.target.closest("button[data-action]");
        if (!b || b.disabled) return;
        const id = Number(b.parentElement.dataset.id), action = b.dataset.action;
        if (action === "logs") return window.__nzxSessionLogs(id);
        if (action === "edit") return window.__nzxEditSession(id);
        if (action === "delete") return window.__nzxDeleteSession(id);
        b.disabled = true;
        try {
          await api("/api/sessions/" + id + "/" + action, { method: "POST" });
          toast(`Session ${{ start: "started", stop: "stopped", restart: "restarted" }[action]}`);
          view.refresh();
        } catch (error) { toast(error.message); }
        finally { b.disabled = false; }
      };
    }
    return () => { view.stop(); sessionView = null; sessions = []; };
  };

  /* ---------- data loaders ---------- */
  const loadServers = async () => {
    servers = (await api("/api/servers")) || [];
    const now = Date.now();
    const ids = new Set(servers.map((server) => String(server.id)));
    for (const server of servers) {
      if (server.name === "local") continue;
      const age = server.last_seen ? now / 1000 - numeric(server.last_seen) : Infinity;
      const stats = server.metrics || {};
      if (age >= 40 || (stats.cpu == null && stats.mem == null && stats.ram_pct == null)) continue;
      const id = String(server.id);
      const history = serverHistory[id] || (serverHistory[id] = { cpu: [], memory: [], sampledAt: 0 });
      if (now - history.sampledAt < 5000) continue;
      const cpu = numeric(stats.cpu);
      const memory = numeric(stats.mem ?? stats.ram_pct);
      if (!history.cpu.length) history.cpu.push(cpu);
      if (!history.memory.length) history.memory.push(memory);
      history.cpu.push(cpu);
      history.memory.push(memory);
      if (history.cpu.length > 30) history.cpu.shift();
      if (history.memory.length > 30) history.memory.shift();
      history.sampledAt = now;
    }
    for (const id of Object.keys(serverHistory)) if (!ids.has(id)) delete serverHistory[id];
  };
  const loadApps = async () => { apps = (await api("/api/apps")) || []; };
  const loadUsers = async () => { users = (await api("/api/users")) || []; };

  const renderConnectedServers = (data, error = "") => {
    const panel = $("#connected-servers-panel");
    if (!panel) return;
    const cpu = data?.cpu || {};
    const memory = data?.memory || {};
    const network = data?.network || {};
    const now = Date.now() / 1000;
    const connectedCount = servers.filter((server) => server.name === "local" || (server.last_seen && now - numeric(server.last_seen) < 40)).length;
    const rows = servers.map((server) => {
      const local = server.name === "local";
      const seen = numeric(server.last_seen);
      const connected = local || (seen > 0 && now - seen < 40);
      const stats = local ? { cpu: cpu.percent, mem: memory.percent } : (server.metrics || {});
      const lastReport = local ? "This server" : seen ? `${Math.max(0, Math.floor(now - seen))}s ago` : "Never";
      return `<tr>
        <td>${esc(server.name)}</td><td>${esc(server.os_name || "—")}</td>
        <td>${esc(server.ip || server.hostname || "—")}</td>
        <td>${connected && stats.cpu != null ? `${numeric(stats.cpu).toFixed(1)}%` : "—"}</td>
        <td>${connected && ((stats.mem ?? stats.ram_pct) != null) ? `${numeric(stats.mem ?? stats.ram_pct).toFixed(1)}%` : "—"}</td>
        <td>${esc(lastReport)}</td>
        <td><span class="pill ${connected ? "online" : "offline"}">${connected ? "Connected" : "Offline"}</span></td>
      </tr>`;
    }).join("");
    const cards = servers.map((server) => {
      const local = server.name === "local";
      const seen = numeric(server.last_seen);
      const connected = local || (seen > 0 && now - seen < 40);
      const stats = local ? {
        cpu: cpu.percent,
        mem: memory.percent,
        mem_used: memory.used,
        mem_total: memory.total,
        disks: data.disks || [],
        load: cpu.load_avg,
        uptime_seconds: data.uptime_seconds,
        download_kbps: network.download_kbps,
        upload_kbps: network.upload_kbps,
      } : (server.metrics || {});
      const load = Array.isArray(stats.load) ? stats.load.map((value) => numeric(value).toFixed(2)).join(" / ") : "—";
      const disks = Array.isArray(stats.disks) ? stats.disks.filter((disk) => disk.fstype !== "squashfs") : [];
      const lastReport = local ? "This server" : seen ? `${Math.max(0, Math.floor(now - seen))}s ago` : "Never";
      return `<div class="card glass" style="background:rgba(9,13,22,.82);border-color:rgba(255,255,255,.12)">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <div><h3>${esc(server.name)}</h3><div class="muted">${esc(server.os_name || "—")} · ${esc(server.ip || server.hostname || "—")}</div></div>
          <span class="pill ${connected ? "online" : "offline"}">${connected ? "Connected" : "Offline"}</span>
        </div>
        <div class="grid cols-2" style="margin-top:12px">
          <div><span class="muted">CPU</span><br><b>${stats.cpu == null ? "—" : `${numeric(stats.cpu).toFixed(1)}%`}</b><svg class="spark" viewBox="0 0 280 40" preserveAspectRatio="none"><path data-server-cpu-graph="${esc(server.id)}" d="" fill="none" stroke="#5b9dff" stroke-width="2"/></svg></div>
          <div><span class="muted">Memory</span><br><b>${stats.mem == null && stats.ram_pct == null ? "—" : `${numeric(stats.mem ?? stats.ram_pct).toFixed(1)}%`}</b><div class="muted">${fmtBytes(stats.mem_used)} / ${fmtBytes(stats.mem_total)}</div><svg class="spark" viewBox="0 0 280 40" preserveAspectRatio="none"><path data-server-memory-graph="${esc(server.id)}" d="" fill="none" stroke="#7c5cff" stroke-width="2"/></svg></div>
          <div><span class="muted">Uptime</span><br><b>${stats.uptime_seconds == null ? "—" : fmtUptime(stats.uptime_seconds)}</b></div>
          <div><span class="muted">Load average</span><br><b>${esc(load)}</b></div>
          <div><span class="muted">↓ Download</span><br><b>${fmtRate(stats.download_kbps)}</b></div>
          <div><span class="muted">↑ Upload</span><br><b>${fmtRate(stats.upload_kbps)}</b></div>
        </div>
        ${disks.length ? `<div style="margin-top:12px"><div class="muted">Storage</div>${disks.map((disk) => `<div style="display:flex;justify-content:space-between;gap:8px;margin-top:5px"><span>${esc(disk.mount || disk.device || "Disk")}</span><span>${fmtBytes(disk.used)} / ${fmtBytes(disk.total)} · ${numeric(disk.percent).toFixed(1)}%</span></div>`).join("")}</div>` : ""}
        <div class="muted" style="margin-top:10px">Last report: ${esc(lastReport)}${!connected && !local ? " · stats may be stale" : ""}</div>
      </div>`;
    }).join("");
    panel.innerHTML = `${error ? `<p class="err">${esc(error)}</p>` : ""}
      <h3>Connected servers <span class="live-tag">${connectedCount} online</span></h3>
      ${servers.length ? `<div style="overflow:auto"><table class="table"><thead><tr><th>Name</th><th>OS</th><th>Address</th><th>CPU</th><th>Memory</th><th>Last seen</th><th>Status</th></tr></thead><tbody>${rows}</tbody></table></div><div class="grid cols-2" style="margin-top:12px">${cards}</div>` : `<p class="muted">No servers are registered.</p>`}`;
    paintServerGraphs(data);
  };

  const renderSystemStatus = (container, data, serverLoadError = "") => {
    const host = data.host || {};
    const cpu = data.cpu || {};
    const memory = data.memory || {};
    const network = data.network || {};
    const disks = (data.disks || []).filter((disk) => disk.fstype !== "squashfs");
    const addresses = network.addresses || [];
    container.innerHTML = `
      <div class="grid cols-4">
        <div class="card glass"><h3>CPU</h3><div class="big" id="cpu-val">—</div><div class="bar"><i id="cpu-bar" style="width:0%"></i></div><svg class="spark" viewBox="0 0 280 40" preserveAspectRatio="none"><path id="cpu-spark" d="" fill="none" stroke="#5b9dff" stroke-width="2"/></svg><div class="muted">${numeric(cpu.cores_logical)} logical cores</div></div>
        <div class="card glass"><h3>Memory</h3><div class="big" id="ram-val">—</div><div class="bar"><i id="ram-bar" style="width:0%"></i></div><svg class="spark" viewBox="0 0 280 40" preserveAspectRatio="none"><path id="ram-spark" d="" fill="none" stroke="#7c5cff" stroke-width="2"/></svg><div class="muted">${fmtBytes(memory.used)} / ${fmtBytes(memory.total)}</div></div>
        <div class="card glass"><h3>Root disk</h3><div class="big" id="disk-val">—</div><div class="bar"><i id="disk-bar" style="width:0%"></i></div><div class="muted">${esc(disks.find((disk) => disk.mount === "/")?.mount || "Storage")}</div></div>
        <div class="card glass"><h3>Uptime</h3><div class="big" id="uptime-live">—</div><div class="muted">Since last boot</div></div>
      </div>
      <div class="grid cols-2" style="margin-top:12px">
        <div class="card glass"><h3>Network ↓ Download</h3><div class="big" id="net-down">—</div><svg class="spark" viewBox="0 0 280 40" preserveAspectRatio="none"><path id="net-down-spark" d="" fill="none" stroke="#3dd6c8" stroke-width="2"/></svg></div>
        <div class="card glass"><h3>Network ↑ Upload</h3><div class="big" id="net-up">—</div><svg class="spark" viewBox="0 0 280 40" preserveAspectRatio="none"><path id="net-up-spark" d="" fill="none" stroke="#ff5c7a" stroke-width="2"/></svg></div>
      </div>
      <div class="grid cols-2" style="margin-top:12px">
        <div class="card glass"><h3>System</h3><table class="table">
          <tbody>
            <tr><th>Hostname</th><td>${esc(host.hostname || "—")}</td></tr>
            <tr><th>Operating system</th><td>${esc(host.os || "—")}</td></tr>
            <tr><th>Architecture</th><td>${esc(host.arch || "—")}</td></tr>
            <tr><th>Python</th><td>${esc(host.python || "—")}</td></tr>
            <tr><th>CPU</th><td>${esc(cpu.model || "—")} · ${numeric(cpu.cores_physical)} physical cores${cpu.freq_mhz ? ` · ${numeric(cpu.freq_mhz).toFixed(0)} MHz` : ""}${cpu.temp_c != null ? ` · ${numeric(cpu.temp_c).toFixed(1)} °C` : ""}</td></tr>
            <tr><th>Swap</th><td>${fmtBytes(memory.swap_used)} / ${fmtBytes(memory.swap_total)} (${numeric(memory.swap_percent).toFixed(1)}%)</td></tr>
          </tbody>
        </table></div>
        <div class="card glass"><h3>Network interfaces</h3>
          ${addresses.length ? `<table class="table"><thead><tr><th>Interface</th><th>Address</th></tr></thead><tbody>${addresses.map((item) => `<tr><td>${esc(item.iface)}</td><td>${esc(item.address)}</td></tr>`).join("")}</tbody></table>` : `<p class="muted">No interface addresses available.</p>`}
        </div>
      </div>
      <div class="card glass" style="margin-top:12px"><h3>Storage</h3>
        ${disks.length ? `<table class="table"><thead><tr><th>Mount</th><th>Filesystem</th><th>Used</th><th>Free</th><th>Usage</th></tr></thead><tbody>${disks.map((disk) => `<tr><td>${esc(disk.mount)}</td><td>${esc(disk.fstype || "—")}</td><td>${fmtBytes(disk.used)} / ${fmtBytes(disk.total)}</td><td>${fmtBytes(disk.free)}</td><td>${numeric(disk.percent).toFixed(1)}%</td></tr>`).join("")}</tbody></table>` : `<p class="muted">No storage data available.</p>`}
      </div>
      <div class="card glass" style="margin-top:12px"><h3>Top processes by memory</h3>
        <table class="table"><thead><tr><th>Process</th><th>CPU</th><th>Memory</th></tr></thead><tbody id="procs-tbody"></tbody></table>
      </div>
      <div id="connected-servers-panel" class="card glass" style="margin-top:12px;background:rgba(9,13,22,.72);border-color:rgba(255,255,255,.12)">Loading connected servers…</div>`;
    paintLive();
    renderConnectedServers(data, serverLoadError);
  };

  /* ---------- render views ---------- */
  const render = async () => {
    if (!me) return;
    resetView();
    const version = generation;
    setNavActive();
    $("#title").textContent = titles[current] || "NZX OS";
    const v = $("#views");
    try {
      if (current === "dashboard") {
        v.innerHTML = `
          <div class="grid cols-4">
            <div class="card glass"><h3>CPU</h3><div class="big" id="cpu-val">—</div><div class="bar"><i id="cpu-bar" style="width:0%"></i></div><svg class="spark" viewBox="0 0 280 40" preserveAspectRatio="none"><defs><linearGradient id="gcpu" x1="0" x2="1"><stop offset="0" stop-color="#5b9dff"/><stop offset="1" stop-color="#3dd6c8"/></linearGradient></defs><path id="cpu-spark" d="" fill="none" stroke="url(#gcpu)" stroke-width="2"/></svg></div>
            <div class="card glass"><h3>RAM</h3><div class="big" id="ram-val">—</div><div class="bar"><i id="ram-bar" style="width:0%"></i></div><svg class="spark" viewBox="0 0 280 40" preserveAspectRatio="none"><defs><linearGradient id="gram" x1="0" x2="1"><stop offset="0" stop-color="#7c5cff"/><stop offset="1" stop-color="#ff5c7a"/></linearGradient></defs><path id="ram-spark" d="" fill="none" stroke="url(#gram)" stroke-width="2"/></svg></div>
            <div class="card glass"><h3>Disk</h3><div class="big" id="disk-val">—</div><div class="bar"><i id="disk-bar" style="width:0%"></i></div></div>
            <div class="card glass"><h3>Uptime <span class="live-tag">LIVE</span></h3><div class="big" id="uptime-live">—</div></div>
          </div>
          <div class="grid cols-2" style="margin-top:12px">
            <div class="card glass"><h3>Network ↓ Download</h3><div class="big" id="net-down">—</div><svg class="spark" viewBox="0 0 280 40" preserveAspectRatio="none"><path id="net-down-spark" d="" fill="none" stroke="#3dd6c8" stroke-width="2"/></svg></div>
            <div class="card glass"><h3>Network ↑ Upload</h3><div class="big" id="net-up">—</div><svg class="spark" viewBox="0 0 280 40" preserveAspectRatio="none"><path id="net-up-spark" d="" fill="none" stroke="#ff5c7a" stroke-width="2"/></svg></div>
          </div>
          <div class="card glass" style="margin-top:12px">
              <h3 style="display:flex;justify-content:space-between;align-items:center;gap:8px">Top processes
                <button class="btn ghost" id="show-all-procs" style="width:auto;margin:0;padding:4px 12px;font-size:11px">Show all →</button>
              </h3>
              <table class="table"><thead><tr><th>Name</th><th>CPU</th><th>RAM</th></tr></thead><tbody id="procs-tbody"></tbody></table>
          </div>`;
        const sap = $("#show-all-procs");
        if (sap) sap.onclick = () => { current = "processes"; render(); };
        paintLive();
      } else if (current === "processes") {
        v.innerHTML = `
          <div class="toolbar">
            <button class="btn ghost" id="procs-back">← Back</button>
            <span class="muted" id="procs-count" style="align-self:center">—</span>
          </div>
          <div class="card glass" style="padding:0;overflow:hidden">
            <div style="max-height:calc(100vh - 220px);overflow:auto">
              <table class="table" style="margin:0">
                <thead style="position:sticky;top:0;background:rgba(10,12,18,.92);backdrop-filter:blur(10px);z-index:2"><tr><th>Name</th><th>PID</th><th>CPU</th><th>RAM</th></tr></thead>
                <tbody id="all-procs-tbody"></tbody>
              </table>
            </div>
          </div>`;
        $("#procs-back").onclick = () => { current = "dashboard"; render(); };
        paintProcesses();
      } else if (current === "metrics") {
        v.innerHTML = `<div class="card glass"><h3>System Status <span class="live-tag">LIVE</span></h3><p class="muted">Loading system metrics…</p></div>`;
        try {
          const m = await api("/api/metrics");
          metrics = m;
          metricsAt = Date.now();
          let serverLoadError = "";
          try { await loadServers(); } catch (e) { serverLoadError = e.message; servers = []; }
          if (version === generation) renderSystemStatus(v, m, serverLoadError);
        } catch (e) { if (version === generation) v.innerHTML = `<div class="card glass err">${esc(e.message)}</div>`; }
      } else if (current === "apps") {
        await loadApps();
        if (generation !== version) return;
        const isAdmin = me?.role === "admin";
        v.innerHTML = `<div class="toolbar">${isAdmin ? `<button class="btn primary" id="add-app" style="width:auto;margin:0">+ Register App</button>` : ""}</div>
          <div class="grid cols-3">${apps.map((a) => `<div class="card glass">
            <h3>${esc(a.icon || "◆")} ${esc(a.name)}</h3>
            <div class="muted" style="font-size:12px">${esc(a.category || "Utilities")} · ${esc(a.server_name || "local")}</div>
            <p>${esc(a.description || "")}</p>
            <a class="btn ghost" href="${esc(safeWebUrl(a.url))}" target="_blank" rel="noopener noreferrer">Open application ↗</a>
            ${isAdmin ? `<button class="btn danger" data-delete-app="${a.id}" style="width:auto;margin-top:8px">Delete</button>` : ""}
          </div>`).join("") || `<div class="muted">No apps registered.</div>`}</div>`;
        if (isAdmin) {
          $("#add-app").onclick = () => formDialog("Register Application", [
            { name: "name", label: "Name", required: true },
            { name: "url", label: "Application URL", type: "url", required: true },
            { name: "server_name", label: "Server name", value: "local" },
            { name: "description", label: "Description" },
            { name: "icon", label: "Icon", value: "◆" },
            { name: "category", label: "Category", value: "Utilities" },
            { name: "health_url", label: "Health check URL", type: "url" },
          ], async (d) => { await api("/api/apps", { method: "POST", body: JSON.stringify(d) }); toast("App registered"); await loadApps(); render(); }, "Register");
          $$("[data-delete-app]").forEach((b) => b.onclick = () => window.__nzxDeleteApp(b.dataset.deleteApp));
        }
      } else if (current === "servers") {
        await loadServers();
        if (generation !== version) return;
        const isAdmin = me?.role === "admin";
        v.innerHTML = `<div class="toolbar">${isAdmin ? `<button class="btn primary" id="add-server" style="width:auto;margin:0">+ Register Server</button>` : ""}</div>
          <div class="grid cols-3">${servers.map((s) => { const age = s.last_seen ? Date.now() / 1000 - numeric(s.last_seen) : null; const online = age != null && age < 40; const m = s.metrics || {};
            return `<div class="card glass"><h3><a class="srv-link" href="http://${esc(s.ip || s.hostname || s.name)}" target="_blank" rel="noopener">${esc(s.name)} ↗</a></h3>
            <div class="muted" style="font-size:12px">${esc(s.os_name || "")} · ${esc(s.ip || "")}</div>
            <div style="margin-top:8px"><span class="status-dot ${online ? "run" : "stop"}"></span>${online ? "Online · " + fmtUptime(m.uptime) : "Offline"}</div>
            ${isAdmin ? `<div style="display:flex;gap:8px;margin-top:10px"><button class="btn ghost" data-agent="${s.id}" style="width:auto">Download Agent</button>${s.name === "local" ? "" : `<button class="btn danger" data-delete-server="${s.id}" style="width:auto">Delete</button>`}</div>` : ""}
            </div>`; }).join("") || `<div class="muted">No servers registered.</div>`}</div>`;
        if (isAdmin) {
          $("#add-server").onclick = () => formDialog("Register Server", [
            { name: "name", label: "Name", required: true },
            { name: "hostname", label: "Hostname" },
            { name: "ip", label: "IP address" },
            { name: "os_name", label: "Operating system", type: "select", value: "Linux", options: [{ value: "Linux", label: "Linux" }, { value: "Windows", label: "Windows" }, { value: "Other", label: "Other" }] },
            { name: "notes", label: "Notes", type: "textarea" },
            { name: "agent_url", label: "Agent URL", type: "url" },
          ], async (d) => { await api("/api/servers", { method: "POST", body: JSON.stringify(d) }); toast("Server registered"); await loadServers(); render(); }, "Register");
          $$("[data-agent]").forEach((b) => b.onclick = () => downloadAgent(b.dataset.agent));
          $$("[data-delete-server]").forEach((b) => b.onclick = () => window.__nzxDeleteServer(b.dataset.deleteServer));
        }
      } else if (current === "console" && me?.role === "admin") {
        leaveView = window.mountConsole(v);
      } else if (current === "sessions") {
        leaveView = mountSessions(v);
      } else if (current === "users") {
        await loadUsers();
        if (generation !== version) return;
        const isAdmin = me?.role === "admin";
        v.innerHTML = `<div class="toolbar">${isAdmin ? `<button class="btn primary" id="invite-user" style="width:auto;margin:0">+ Invite User</button>` : ""}</div>
          <table class="table glass" style="padding:14px"><thead><tr><th>Username</th><th>Role</th><th>Created</th></tr></thead>
          <tbody>${users.map((u) => `<tr><td>${esc(u.username)}</td><td>${esc(u.role)}</td><td class="muted">${esc(u.created_at || "")}</td></tr>`).join("")}</tbody></table>`;
        const inv = $("#invite-user"); if (inv) inv.onclick = () => formDialog("Invite User", [
          { name: "username", label: "Username", required: true }, { name: "password", label: "Password", type: "password", required: true },
          { name: "role", label: "Role", type: "select", options: [{ value: "user", label: "User" }, { value: "admin", label: "Admin" }] },
        ], async (d) => { await api("/api/users/invite", { method: "POST", body: JSON.stringify(d) }); toast("User invited"); render(); }, "Invite");
      } else if (current === "settings") {
        v.innerHTML = `<div class="card glass"><h3>Settings</h3>
          <p class="muted">Signed in as <b>${esc(me?.username || "?")}</b> (${esc(me?.role || "")})</p>
          <button class="btn primary" id="change-pw" style="width:auto;margin:10px 0">Change password</button>
          <div><button class="btn danger" id="settings-logout">Log out</button></div></div>`;
        $("#settings-logout").onclick = signOut;
        $("#change-pw").onclick = () => formDialog("Change Password", [
          { name: "current_password", label: "Current password", type: "password", required: true },
          { name: "new_password", label: "New password", type: "password", required: true },
        ], async (d) => { await api("/api/users/me/password", { method: "POST", body: JSON.stringify(d) }); toast("Password changed"); }, "Update");
      }
    } catch (e) { if (version === generation) v.innerHTML = `<div class="card glass err">${esc(e.message)}</div>`; }
  };

  /* ---------- nav ---------- */
  $$("#nav button").forEach(b => b.onclick = () => {
    if (current === b.dataset.view) return;
    current = b.dataset.view;
    render();
  });
  window.addEventListener("pagehide", resetView);
  window.addEventListener("pageshow", e => { if (e.persisted && me) render(); });

  const signOut = async () => {
    resetView();
    try { await api("/api/auth/logout", { method: "POST" }); }
    catch (e) { toast(e.message); }
    showLogin();
  };
  $("#logout").onclick = signOut;

  /* ---------- login ---------- */
  $("#login-pass").minLength = 1;
  $("#login-form").onsubmit = async (e) => {
    e.preventDefault();
    const error = $("#login-err") || $("#login-error");
    if (error) error.textContent = "";
    try {
      await api("/api/auth/login", { method: "POST", body: JSON.stringify({ username: $("#login-user").value, password: $("#login-pass").value }) });
      await boot();
    } catch (err) { if (error) error.textContent = err.message; }
  };

  const boot = async () => {
    me = await api("/api/auth/me");
    $('#nav [data-view="console"]').classList.toggle("hidden", me.role !== "admin");
    const who = $("#who") || $("#me");
    if (who) who.textContent = me.username;
    const login = $("#login") || $("#login-screen");
    login?.classList.add("hidden");
    $("#shell")?.classList.remove("hidden");
    connectWs();
    try { await loadServers(); } catch {}
    try { await loadApps(); } catch {}
    if (!me) return;
    render();
    clearInterval(serverTimer);
    serverTimer = setInterval(async () => {
      if (current !== "servers" && current !== "metrics") return;
      try {
        await loadServers();
        if (current === "servers") await render();
        else renderConnectedServers(metrics);
      } catch (e) {
        if (current === "metrics") renderConnectedServers(metrics, e.message);
        else toast("Could not refresh servers: " + e.message);
      }
    }, 10000);
  };

  boot().catch(showLogin);
})();
