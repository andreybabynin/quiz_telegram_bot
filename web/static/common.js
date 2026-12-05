// Shared helpers for play / screen / admin pages.

// Build DOM safely: h("div", {class: "x"}, "text", child). Text is never parsed as HTML.
function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "style") el.style.cssText = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

const $ = (sel) => document.querySelector(sel);
const LETTERS = ["A", "B", "C", "D", "E", "F", "G", "H"];

// Server time minus local time, so every device shows the same countdown.
let clockOffset = 0;
const serverNow = () => Date.now() / 1000 + clockOffset;

function remainingSeconds(question) {
  if (!question) return null;
  if (question.paused_left !== null && question.paused_left !== undefined) return question.paused_left;
  if (!question.deadline) return null;
  return Math.max(0, question.deadline - serverNow());
}

// WebSocket with automatic reconnect. hello() returns the first message to send.
function connect({ hello, onMessage, onStatus }) {
  let ws, delay = 500, pingTimer, stopped = false;

  function open() {
    if (stopped) return;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${location.host}/ws`);
    ws.onopen = () => {
      delay = 500;
      ws.send(JSON.stringify(hello()));
      onStatus && onStatus(true);
      clearInterval(pingTimer);
      pingTimer = setInterval(() => ws.readyState === 1 && ws.send('{"type":"ping"}'), 25000);
    };
    ws.onmessage = (e) => {
      const msg = JSON.parse(e.data);
      if (msg.server_now) clockOffset = msg.server_now - Date.now() / 1000;
      onMessage(msg);
    };
    ws.onclose = () => {
      clearInterval(pingTimer);
      onStatus && onStatus(false);
      if (stopped) return;
      setTimeout(open, delay + Math.random() * 500);  // jitter: 100 phones must not reconnect at once
      delay = Math.min(delay * 2, 5000);
    };
  }

  // Phones freeze background tabs; reconnect as soon as the page is visible again.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && ws && ws.readyState > 1) { delay = 0; open(); }
  });

  open();
  return {
    send: (msg) => ws && ws.readyState === 1 && (ws.send(JSON.stringify(msg)), true),
    stop: () => { stopped = true; ws && ws.close(); },
  };
}

// Countdown ring/bar updater. render(el, question) is called every frame.
function startTicker(fn) {
  const loop = () => { fn(); requestAnimationFrame(loop); };
  requestAnimationFrame(loop);
}

function formatSeconds(s, question) {
  if (s === null) return "";
  return (question && question.paused_left != null ? "⏸ " : "") + String(Math.ceil(s));
}

function plural(n, one, few, many) {
  const m10 = n % 10, m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return one;
  if (m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20)) return few;
  return many;
}
