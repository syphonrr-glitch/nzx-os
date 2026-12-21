/* One interactive shell per Console view. No queued input or command replay. */
window.mountConsole = (root) => {
  root.innerHTML = `
    <section class="glass card command-console">
      <div class="console-head">
        <div>
          <h2 id="console-host">NZX host</h2>
          <span class="muted">Bash · Closing this view ends the shell</span>
        </div>
        <span id="console-state" class="pill" role="status">Connecting</span>
        <button class="btn ghost" id="console-toggle" type="button">Disconnect</button>
      </div>
      <pre class="term" id="console-screen" tabindex="0" aria-label="Live console output"></pre>
      <form id="console-form" class="cmd-row" autocomplete="off">
        <input id="console-line" placeholder="Enter a command" aria-label="Command" disabled
          autocapitalize="off" autocorrect="off" spellcheck="false" maxlength="4096" />
        <button type="button" id="console-stop" class="btn ghost" disabled>Ctrl+C</button>
        <button type="submit" id="console-run" class="btn primary" disabled>Run</button>
      </form>
      <div class="muted" id="console-help">Enter to run · ↑ ↓ for history · Ctrl+C to interrupt</div>
    </section>`;
  const byId = id => root.querySelector("#console-" + id);
  const host = byId("host"), state = byId("state"), screen = byId("screen");
  const form = byId("form"), line = byId("line"), interrupt = byId("stop");
  const toggle = byId("toggle"), run = byId("run"), help = byId("help");
  const hint = help.textContent;
  let socket = null, history = [], position = 0, draft = "", timer;

  function enable(ready) {
    line.disabled = interrupt.disabled = run.disabled = !ready;
    state.className = "pill " + (ready ? "online" : "offline");
    state.textContent = ready ? "Live" : "Disconnected";
  }

  function close(message) {
    clearTimeout(timer);
    const old = socket;
    socket = null;
    if (old) old.close();
    enable(false);
    toggle.textContent = "Reconnect";
    help.textContent = message;
    line.value = draft = "";
    history = [];
    position = 0;
  }

  function connect() {
    host.textContent = "NZX host";
    state.className = "pill";
    state.textContent = "Connecting";
    toggle.textContent = "Disconnect";
    screen.textContent = "";
    help.textContent = "Opening a new shell…";
    const url = (location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws/console";
    const connection = new WebSocket(url);
    socket = connection;
    timer = setTimeout(() => close("No response from the console. Check the host and WebSocket connection."), 12000);
    connection.onmessage = event => {
      if (socket !== connection) return;
      const data = JSON.parse(event.data);
      if (line.disabled) {
        clearTimeout(timer);
        host.textContent = data.user + "@" + data.host;
        enable(true);
        help.textContent = hint;
        line.focus();
      }
      const follow = screen.scrollHeight - screen.clientHeight - screen.scrollTop < 32;
      screen.textContent = data.screen;
      if (follow) screen.scrollTop = screen.scrollHeight;
    };
    connection.onclose = () => {
      if (socket !== connection) return;
      close(line.disabled
        ? "Unable to connect. Check your admin login, HTTPS or VPN address, and tmux on the server."
        : "Shell ended. Reconnect to start a new shell.");
    };
  }

  function send(value) {
    if (line.disabled || socket?.readyState !== WebSocket.OPEN) return false;
    if (new TextEncoder().encode(value).length > 4096) {
      help.textContent = "Command too long. The limit is 4096 bytes.";
      return false;
    }
    socket.send(value);
    help.textContent = hint;
    line.value = draft = "";
    position = history.length;
    screen.scrollTop = screen.scrollHeight;
    line.focus();
    return true;
  }

  form.onsubmit = event => {
    event.preventDefault();
    const value = line.value;
    if (send(value) && value && !value.startsWith(" ") && value !== history.at(-1)) {
      history.push(value);
      if (history.length > 100) history.shift();
      position = history.length;
    }
  };
  interrupt.onclick = () => send("\x03");
  line.onkeydown = event => {
    if (event.ctrlKey && event.key.toLowerCase() === "c" && line.selectionStart === line.selectionEnd) {
      event.preventDefault();
      interrupt.onclick();
    } else if (event.key === "ArrowUp" || event.key === "ArrowDown") {
      event.preventDefault();
      if (position === history.length) draft = line.value;
      position = Math.max(0, Math.min(history.length, position + (event.key === "ArrowUp" ? -1 : 1)));
      line.value = history[position] ?? draft;
      line.setSelectionRange(line.value.length, line.value.length);
    }
  };
  toggle.onclick = () => socket ? close("Disconnected. Reconnect to start a new shell.") : connect();
  connect();
  return () => close("");
};
