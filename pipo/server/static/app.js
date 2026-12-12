"use strict";
// PIPO web UI. All state comes from the server over one WebSocket; this file only renders it.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

const STATE_LABEL = {
  idle: "Ready", listening: "Listening…", transcribing: "Transcribing…", thinking: "Thinking…",
  tool: "Working…", speaking: "Speaking…", error: "Error",
};
const HINTS = {
  idle: "Press Space or tap PIPO to talk",
  listening: "I'm listening… tap me again when you're done, or just pause.",
  transcribing: "Turning your speech into text…",
  thinking: "Thinking…",
  tool: "Running a task…",
  speaking: "Speaking. Press Esc or ■ to interrupt.",
  error: "Something went wrong. See the message below.",
};

let ws = null;
let pageId = null; // this page's id; only the page PIPO names captures the microphone
let settings = {};
let state = "idle";
let streamingEl = null;   // assistant bubble being streamed
let lastAssistantEl = null;
let pendingSources = [];
let reconnectDelay = 500;
let lastConfirmPrompt = null;

function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws?token=${encodeURIComponent(window.PIPO_TOKEN)}`);
  ws.onopen = () => {
    reconnectDelay = 500; hideBanner(); sessionStorage.removeItem("pipo-reloaded");
    if (BrowserMic.supported) send({ type: "mic_capable" });
  };
  ws.onmessage = (e) => handle(JSON.parse(e.data));
  ws.onclose = (e) => {
    // The server issues a new token each launch: reload once to pick it up after a restart.
    if (e.code === 4403 && !sessionStorage.getItem("pipo-reloaded")) {
      sessionStorage.setItem("pipo-reloaded", "1");
      location.reload();
      return;
    }
    setState("error", e.code === 4403 ? "Not authorised. Reload the page." : "Disconnected. Reconnecting…");
    if (e.code !== 4403) setTimeout(connect, reconnectDelay = Math.min(reconnectDelay * 2, 8000));
  };
}

// ------------------------------------------------------- browser microphone
// PIPO asks the page to capture (mic_capture events); audio is converted to 16 kHz mono 16-bit and streamed
// to the local server over this WebSocket, where Whisper transcribes it. The browser's own noise suppression
// and automatic gain help quiet Bluetooth headsets. Capture stops when PIPO stops listening.
const BrowserMic = (() => {
  const supported = !!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia &&
                       window.AudioWorkletNode);
  const FRAME = 480; // 30 ms at 16 kHz
  const workletSource = `
    class Pcm16 extends AudioWorkletProcessor {
      constructor() { super(); this.step = sampleRate / 16000; this.pos = 0; this.acc = 0; this.cnt = 0;
                      this.out = new Int16Array(${FRAME}); this.n = 0; }
      process(inputs) {
        const ch = inputs[0] && inputs[0][0];
        if (!ch) return true;
        for (let i = 0; i < ch.length; i++) {
          this.acc += ch[i]; this.cnt += 1; this.pos += 1;
          if (this.pos >= this.step) {           // average the samples in each output period (simple low-pass)
            this.pos -= this.step;
            const v = this.acc / this.cnt; this.acc = 0; this.cnt = 0;
            this.out[this.n++] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
            if (this.n === ${FRAME}) { this.port.postMessage(this.out.buffer.slice(0)); this.n = 0; }
          }
        }
        return true;
      }
    }
    registerProcessor("pipo-pcm16", Pcm16);`;
  const CONSTRAINTS = { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true };
  let stream = null, ctx = null, node = null, starting = null, stopTimer = null;

  // Match the mic PIPO would choose itself (e.g. "Headset (Smokin' Buds)") against the browser's device labels.
  async function findDevice(prefer) {
    if (!prefer) return null;
    const tag = (prefer.match(/\(([^)]+)\)?/) || [])[1];
    const devices = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput" && d.label);
    const want = (tag || prefer).toLowerCase().slice(0, 25);
    const hit = devices.find((d) => d.deviceId !== "default" && d.deviceId !== "communications" &&
                                    d.label.toLowerCase().includes(want));
    return hit ? hit.deviceId : null;
  }
  async function open(deviceId) {
    return navigator.mediaDevices.getUserMedia({ audio: deviceId ? { ...CONSTRAINTS, deviceId: { exact: deviceId } } : CONSTRAINTS });
  }
  async function start(prefer) {
    clearTimeout(stopTimer);
    if (stream || starting) return starting;
    starting = (async () => {
      try {
        let id = await findDevice(prefer);
        stream = await open(id);
        if (!id && prefer) {            // labels only become visible after the first permission grant
          id = await findDevice(prefer);
          const current = stream.getAudioTracks()[0].getSettings().deviceId;
          if (id && id !== current) { stream.getTracks().forEach((t) => t.stop()); stream = await open(id); }
        }
        try { ctx = new AudioContext({ sampleRate: 16000 }); } catch { ctx = new AudioContext(); }
        const url = URL.createObjectURL(new Blob([workletSource], { type: "application/javascript" }));
        await ctx.audioWorklet.addModule(url);
        URL.revokeObjectURL(url);
        const src = ctx.createMediaStreamSource(stream);
        node = new AudioWorkletNode(ctx, "pipo-pcm16");
        node.port.onmessage = (e) => { if (ws && ws.readyState === WebSocket.OPEN) ws.send(e.data); };
        const mute = ctx.createGain(); mute.gain.value = 0;   // keeps the graph running without playing anything
        src.connect(node); node.connect(mute); mute.connect(ctx.destination);
        const label = stream.getAudioTracks()[0].label;
        $("#mic-btn").title = `Talk (browser mic: ${label})`;
        send({ type: "mic_info", label });
      } catch (err) {
        const message = err && err.name === "NotAllowedError"
          ? "Microphone access is blocked for this page. Allow it from the icon in the address bar."
          : `Browser microphone error: ${err && (err.message || err.name)}`;
        send({ type: "mic_error", message });
        stopNow();
      } finally {
        starting = null;
      }
    })();
    return starting;
  }
  // Short grace period: conversation and wake modes stop and restart listening between turns, and
  // re-opening a Bluetooth mic each time is slow.
  function stop() { clearTimeout(stopTimer); stopTimer = setTimeout(stopNow, 1500); }
  function stopNow() {
    clearTimeout(stopTimer);
    if (node) { node.port.onmessage = null; node.disconnect(); node = null; }
    if (ctx) { ctx.close().catch(() => {}); ctx = null; }
    if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
  }
  return { supported, start, stop, stopNow };
})();

function send(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
}

// ---------------------------------------------------------------- rendering
function setState(s, label) {
  state = s;
  const orb = $("#orb");
  orb.className = "bot " + s;
  $("#state-dot").className = "dot " + s;
  $("#state-label").textContent = label || STATE_LABEL[s] || s;
  $("#hint").textContent = (HINTS[s] || "").replace("PIPO", (settings && settings.assistant_name) || "PIPO");
  $("#mic-btn").classList.toggle("on", s === "listening");
  if (s !== "listening") orb.style.setProperty("--lvl", 0);
  if (s === "idle") happyFlash();
}

function scrollDown() {
  const t = $("#transcript");
  t.scrollTop = t.scrollHeight;
}

function addMsg(role, text, meta) {
  const el = document.createElement("div");
  el.className = "msg " + role;
  el.textContent = text;
  if (meta) {
    const m = document.createElement("span");
    m.className = "meta";
    m.textContent = meta;
    el.appendChild(m);
  }
  $("#transcript").appendChild(el);
  scrollDown();
  return el;
}

function addEvent(text, err) {
  const el = document.createElement("div");
  el.className = "event" + (err ? " err" : "");
  el.textContent = text;
  $("#transcript").appendChild(el);
  scrollDown();
}

function attachSources(el, sources) {
  if (!el || !sources || !sources.length) return;
  let box = el.querySelector(".sources");
  if (!box) { box = document.createElement("div"); box.className = "sources"; el.appendChild(box); }
  const seen = new Set([...box.querySelectorAll("a")].map((a) => a.href));
  for (const s of sources.slice(0, 5)) {
    if (!s.url || !/^https?:\/\//.test(s.url) || seen.has(s.url)) continue;
    const a = document.createElement("a");
    a.href = s.url; a.target = "_blank"; a.rel = "noopener noreferrer";
    a.textContent = s.title || new URL(s.url).hostname;
    a.title = s.url;
    box.appendChild(a);
  }
}

function showBanner(text) { const b = $("#banner"); b.textContent = text; b.classList.remove("hidden"); }
function hideBanner() { $("#banner").classList.add("hidden"); }

function confirmCard(prompt, risk) {
  $$(".confirm-card").forEach((c) => c.remove());
  const card = document.createElement("div");
  card.className = "confirm-card";
  card.innerHTML = `<div class="risk"></div><div class="q"></div>
    <div class="row"><button class="btn primary" data-a="1">Yes, do it</button><button class="btn" data-a="0">No</button></div>`;
  card.querySelector(".risk").textContent = (risk || "sensitive") + " action: needs your OK";
  card.querySelector(".q").textContent = prompt;
  card.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    send({ type: "confirm", accept: b.dataset.a === "1" });
    card.remove();
  }));
  $("#transcript").appendChild(card);
  scrollDown();
}

function fmtTime(ts) {
  return new Date(ts * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

// A short happy-eyes moment after PIPO finishes a reply.
let happyTimer = null;
function happyFlash() {
  const orb = $("#orb");
  if (!lastAssistantEl) return;
  orb.classList.add("happy");
  clearTimeout(happyTimer);
  happyTimer = setTimeout(() => orb.classList.remove("happy"), 1600);
}

// ----------------------------------------------------------------- messages
function handle(m) {
  switch (m.type) {
    case "hello": {
      settings = m.settings;
      $("#assistant-name").textContent = settings.assistant_name || "PIPO";
      document.title = settings.assistant_name || "PIPO";
      $("#llm-badge").textContent = "LLM: " + m.llm;
      $("#transcript").innerHTML = "";
      for (const msg of m.messages) addMsg(msg.role, msg.content);
      if (!m.messages.length) addEvent(`Hi! I'm ${settings.assistant_name || "PIPO"}. Ask me anything, or tell me to open an app, check the weather, set a timer…`);
      (m.warnings || []).length ? showBanner(m.warnings.join(" ")) : hideBanner();
      $("#wake-badge").classList.toggle("hidden", !m.wake_mode);
      $("#wake-toggle").checked = !!m.wake_mode;
      if (!m.voice_available) { $("#mic-btn").disabled = true; $("#orb").disabled = true; }
      if (m.pending) confirmCard(m.pending.prompt);
      setState(m.state);
      fillSettings();
      break;
    }
    case "state":
      setState(m.state, m.state === "tool" && m.tool ? `Running ${m.tool.replaceAll("_", " ")}…` : undefined);
      if (m.state === "error" && m.message) addEvent(m.message, true);
      break;
    case "page":
      pageId = m.id;
      break;
    case "mic_capture":
      if (m.active && m.page === pageId) BrowserMic.start(m.prefer || ""); else BrowserMic.stop();
      break;
    case "level":
      if (state === "listening") $("#orb").style.setProperty("--lvl", Math.min(1, m.value * 3));
      break;
    case "user":
      if (m.source !== "button") addMsg("user", m.text, m.source === "voice" ? "🎙 voice" : "");
      streamingEl = null; pendingSources = [];
      break;
    case "transcript":
      if (!m.text) addEvent("No speech recognised.");
      break;
    case "assistant_delta":
      if (!streamingEl) streamingEl = addMsg("assistant", "");
      streamingEl.firstChild ? (streamingEl.firstChild.textContent += m.text) : streamingEl.append(m.text);
      scrollDown();
      break;
    case "assistant": {
      if (m.text && m.text === lastConfirmPrompt && !streamingEl) { lastConfirmPrompt = null; break; }  // shown as a card
      let el = streamingEl;
      if (el) { el.firstChild.textContent = m.text; } else { el = addMsg("assistant", m.text); }
      if (m.metrics && m.metrics.total_s !== undefined) {
        const meta = document.createElement("span");
        meta.className = "meta";
        meta.textContent = `${m.category || ""} · ${m.metrics.route || ""} · ${m.metrics.total_s}s`;
        el.appendChild(meta);
      }
      attachSources(el, pendingSources);
      lastAssistantEl = el; streamingEl = null; pendingSources = [];
      break;
    }
    case "sources":
      pendingSources.push(...m.sources);
      break;
    case "tool":
      if (m.status === "running") addEvent(`⚙ ${m.name.replaceAll("_", " ")}`);
      else if (m.status === "failed") addEvent(`⚠ ${m.name.replaceAll("_", " ")} failed`, true);
      if (m.sources && m.sources.length) pendingSources.push(...m.sources);
      break;
    case "confirm":
      lastConfirmPrompt = m.prompt;
      confirmCard(m.prompt, m.risk);
      break;
    case "confirm_resolved":
      $$(".confirm-card").forEach((c) => c.remove());
      break;
    case "reminder":
      addEvent("⏰ " + m.message);
      break;
    case "info":
      addEvent(m.message);
      break;
    case "error":
      addEvent(m.message, true);
      break;
    case "wake_mode":
      $("#wake-badge").classList.toggle("hidden", !m.enabled);
      $("#wake-toggle").checked = m.enabled;
      break;
    case "wake":
      addEvent("Wake word heard");
      break;
    case "new_conversation":
      $("#transcript").innerHTML = "";
      addEvent("New conversation");
      break;
    case "settings":
      settings = m.settings;
      $("#llm-badge").textContent = "LLM: " + m.llm;
      $("#assistant-name").textContent = settings.assistant_name || "PIPO";
      break;
    case "settings_saved":
      $("#settings-msg").textContent = m.changed.length ? "Saved ✓" : "No changes";
      setTimeout(() => ($("#settings-msg").textContent = ""), 2500);
      break;
    case "conversations": renderConversations(m.items); break;
    case "conversation": renderConversation(m.messages); break;
    case "facts": renderFacts(m.facts); break;
    case "memory_cleared":
      addEvent(m.what === "history" ? "Conversation history deleted" : "Memory cleared");
      if (m.what === "history") send({ type: "conversations" });
      else renderFacts([]);
      break;
    case "audit": renderAudit(m.items); break;
    case "devices": renderDevices(m); break;
    case "voices": renderVoices(m.voices); break;
    case "export": downloadJSON(m.data); break;
  }
}

// ------------------------------------------------------------------ panels
function openPanel(name) {
  $("#drawer").classList.add("open");
  $("#drawer").setAttribute("aria-hidden", "false");
  $$(".panel").forEach((p) => p.classList.toggle("active", p.dataset.panel === name));
  $("#drawer-title").textContent = name[0].toUpperCase() + name.slice(1);
  if (name === "history") { $("#conv-view").classList.add("hidden"); send({ type: "conversations" }); }
  if (name === "memory") send({ type: "memory", action: "facts" });
  if (name === "activity") send({ type: "audit" });
  if (name === "settings") { fillSettings(); send({ type: "devices" }); send({ type: "voices" }); }
}
function closePanel() { $("#drawer").classList.remove("open"); $("#drawer").setAttribute("aria-hidden", "true"); }

function renderConversations(items) {
  const list = $("#conv-list");
  list.innerHTML = "";
  if (!items.length) { list.innerHTML = '<p class="muted">No saved conversations.</p>'; return; }
  for (const c of items) {
    const it = document.createElement("div");
    it.className = "item";
    it.innerHTML = "<span></span><small></small>";
    it.firstChild.textContent = c.title || "(untitled)";
    it.lastChild.textContent = `${fmtTime(c.started)} · ${c.n}`;
    it.onclick = () => send({ type: "conversation", id: c.id });
    list.appendChild(it);
  }
}
function renderConversation(msgs) {
  const v = $("#conv-view");
  v.innerHTML = "";
  for (const m of msgs) {
    const p = document.createElement("p");
    const b = document.createElement("b");
    b.textContent = (m.role === "user" ? "You" : settings.assistant_name || "PIPO") + ": ";
    p.append(b, m.content);
    v.appendChild(p);
  }
  v.classList.remove("hidden");
}
function renderFacts(facts) {
  const ul = $("#fact-list");
  ul.innerHTML = "";
  if (!facts.length) { ul.innerHTML = '<li class="muted">Nothing remembered yet.</li>'; return; }
  for (const f of facts) {
    const li = document.createElement("li");
    const span = document.createElement("span");
    span.textContent = f.text;
    const del = document.createElement("button");
    del.className = "btn tiny danger"; del.textContent = "Forget";
    del.onclick = () => send({ type: "memory", action: "delete_fact", id: f.id });
    li.append(span, del);
    ul.appendChild(li);
  }
}
function renderAudit(items) {
  const list = $("#audit-list");
  list.innerHTML = items.length ? "" : '<p class="muted">No tool activity yet.</p>';
  for (const a of items) {
    const it = document.createElement("div");
    it.className = "item";
    const head = document.createElement("div");
    head.innerHTML = `<b></b> <span class="${a.status}"></span> <small></small>`;
    head.querySelector("b").textContent = a.tool;
    head.querySelector("span").textContent = a.status;
    head.querySelector("small").textContent = fmtTime(a.ts);
    const det = document.createElement("small");
    det.textContent = a.detail || a.args;
    it.append(head, det);
    list.appendChild(it);
  }
}
function fillSettings() {
  const f = $("#settings-form");
  for (const el of f.elements) {
    if (!el.name || !(el.name in settings)) continue;
    if (el.type === "checkbox") el.checked = !!settings[el.name];
    else if (el.tagName !== "SELECT" || [...el.options].some((o) => o.value === String(settings[el.name] ?? ""))) {
      el.value = settings[el.name] ?? "";
    }
  }
}
function renderDevices(m) {
  for (const [sel, list, key] of [["#input-device", m.inputs, "input_device"], ["#output-device", m.outputs, "output_device"]]) {
    const s = $(sel);
    s.innerHTML = key === "input_device"
      ? '<option value="">Automatic (headset\u2019s own mic when using a headset)</option>'
      : '<option value="">System default</option>';
    for (const d of list) {
      const o = document.createElement("option");
      o.value = d.index; o.textContent = `${d.name} (${d.api})`;
      s.appendChild(o);
    }
    s.value = settings[key] ?? "";
  }
}
function renderVoices(voices) {
  fillVoices($("#voice-select"), settings.tts_voice, voices);
  fillVoices($("#voice-select-hi"), settings.tts_voice_hi, voices.filter((v) => v.locale.startsWith("hi-")));
}
function fillVoices(s, cur, voices) {
  if (!s) return;
  s.innerHTML = "";
  const list = voices.length ? voices : [{ name: cur, locale: "", gender: "" }];
  for (const v of list.sort((a, b) => a.locale.localeCompare(b.locale) || a.name.localeCompare(b.name))) {
    const o = document.createElement("option");
    o.value = v.name; o.textContent = `${v.name} ${v.gender ? "· " + v.gender : ""}`;
    s.appendChild(o);
  }
  s.value = cur;
}
function downloadJSON(data) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `pipo-export-${new Date().toISOString().slice(0, 10)}.json`;
  a.click();
  URL.revokeObjectURL(a.href);
}

// ------------------------------------------------------------------ wiring
function micPress() { send({ type: "mic" }); }

$("#orb").addEventListener("click", micPress);
$("#mic-btn").addEventListener("click", micPress);
$("#stop-btn").addEventListener("click", () => send({ type: "stop" }));
$("#new-chat").addEventListener("click", () => send({ type: "new_chat" }));
$("#text-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const v = $("#text-input").value.trim();
  if (!v) return;
  send({ type: "text", text: v });
  $("#text-input").value = "";
});
$$(".nav-btn").forEach((b) => b.addEventListener("click", () => openPanel(b.dataset.panel)));
$("#drawer-close").addEventListener("click", closePanel);
$("#clear-history").addEventListener("click", () => {
  if (confirm("Delete ALL saved conversation history? This cannot be undone.")) send({ type: "memory", action: "clear_history" });
});
$("#clear-facts").addEventListener("click", () => {
  if (confirm("Forget everything PIPO was asked to remember?")) send({ type: "memory", action: "clear_facts" });
});
$("#export-btn").addEventListener("click", () => send({ type: "export" }));
$("#wake-toggle").addEventListener("change", (e) => send({ type: "wake", enabled: e.target.checked }));
$("#settings-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const updates = {};
  for (const el of e.target.elements) {
    if (!el.name) continue;
    const v = el.type === "checkbox" ? el.checked : el.value;
    if (String(v) !== String(settings[el.name] ?? "")) updates[el.name] = v;
  }
  send({ type: "settings", updates });
});

document.addEventListener("keydown", (e) => {
  const typing = ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName);
  if (e.key === "Escape") {
    if ($("#drawer").classList.contains("open")) closePanel();
    else send({ type: "stop" });
  } else if (e.code === "Space" && !typing && !e.repeat) {
    e.preventDefault();
    micPress();
  }
});

connect();
