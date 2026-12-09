/* Baymax frontend: vanilla JS, no dependencies, no network calls except to this local server. */
(() => {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const el = (tag, cls, html) => { const n = document.createElement(tag); if (cls) n.className = cls; if (html != null) n.innerHTML = html; return n; };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const state = { history: [], busy: false, health: null, tts: localStorage.getItem("baymax.tts") === "1", location: "" };
  const main = document.querySelector(".main");
  const chat = $("#chat");
  const faceWrap = $("#face-wrap");
  const caption = $("#face-caption");

  // ------------------------------------------------------------------ face
  function setFace(mood, text) {
    faceWrap.dataset.state = mood;
    if (text != null) caption.textContent = text;
  }

  // ------------------------------------------------------------------ markdown (tiny + safe: escape first)
  function md(src) {
    const lines = esc(src).split(/\n/);
    let html = "", list = null;
    const inline = (s) => s
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*(?!\s)(.+?)\*(?!\*)/g, "$1<em>$2</em>")
      .replace(/`(.+?)`/g, "<code>$1</code>");
    const close = () => { if (list) { html += `</${list}>`; list = null; } };
    for (const raw of lines) {
      const line = raw.trimEnd();
      let m;
      if ((m = line.match(/^\s*[-*•]\s+(.*)/))) { if (list !== "ul") { close(); html += "<ul>"; list = "ul"; } html += `<li>${inline(m[1])}</li>`; }
      else if ((m = line.match(/^\s*\d+[.)]\s+(.*)/))) { if (list !== "ol") { close(); html += "<ol>"; list = "ol"; } html += `<li>${inline(m[1])}</li>`; }
      else if (!line.trim()) { close(); }
      else if ((m = line.match(/^#{1,4}\s+(.*)/))) { close(); html += `<p><strong>${inline(m[1])}</strong></p>`; }
      else { close(); html += `<p>${inline(line)}</p>`; }
    }
    close();
    return html;
  }

  // ------------------------------------------------------------------ chat rendering
  function scrollDown() { chat.scrollTop = chat.scrollHeight; }
  function startChatting() { main.classList.add("chatting"); $("#suggestions")?.remove(); }

  function addMessage(role, text, extra = {}) {
    startChatting();
    const n = el("div", `msg ${role}${extra.cls ? " " + extra.cls : ""}`);
    if (extra.html) n.innerHTML = extra.html; else n.innerHTML = role === "user" ? `<p>${esc(text)}</p>` : md(text);
    chat.appendChild(n);
    scrollDown();
    return n;
  }

  function addTrace() {
    const wrap = el("div", "trace");
    wrap.innerHTML = `<details><summary>Checking your health record…</summary><ol></ol></details>`;
    chat.appendChild(wrap);
    return {
      wrap,
      add(label, detail) {
        wrap.querySelectorAll("li.running").forEach((li) => li.classList.remove("running"));
        const li = el("li", "running", `${esc(label)}${detail ? ` <code>${esc(detail)}</code>` : ""}`);
        wrap.querySelector("ol").appendChild(li);
        wrap.querySelector("summary").textContent = label + "…";
        scrollDown();
      },
      finish(n) {
        wrap.querySelectorAll("li.running").forEach((li) => li.classList.remove("running"));
        wrap.querySelector("summary").textContent = n ? `Checked ${n} part${n > 1 ? "s" : ""} of your record` : "Thought it over";
      },
    };
  }

  function showSuggestions() {
    const box = el("div", "suggestions");
    box.id = "suggestions";
    [
      ["I am not feeling well", null],
      ["Rate my discomfort", "scale"],
      ["What do my latest lab results mean?", null],
      ["Can I take ibuprofen for a headache?", null],
      ["How is my blood pressure trending?", null],
    ].forEach(([label, action]) => {
      const b = el("button", null, esc(label));
      b.onclick = () => action === "scale" ? toggleScale(true) : send(label);
      box.appendChild(b);
    });
    $("#stage").after(box);
  }

  // ------------------------------------------------------------------ triage banner
  function showTriage(t) {
    const b = $("#triage-banner");
    b.classList.remove("hidden", "urgent");
    if (t.level === "urgent") b.classList.add("urgent");
    $("#triage-headline").textContent = t.headline;
    $("#triage-reasons").textContent = (t.reasons || []).join(" ");
    const call = $("#triage-call");
    call.textContent = t.level === "crisis" ? "Call or text 988" : "Call 911";
    call.href = t.level === "crisis" ? "tel:988" : "tel:911";
    if (t.level !== "urgent") setFace("alert", "Your safety comes first.");
  }
  $("#triage-close").onclick = () => $("#triage-banner").classList.add("hidden");

  // ------------------------------------------------------------------ SSE over fetch (POST)
  async function* sseStream(resp) {
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
        let event = "message", data = "";
        for (const line of chunk.split("\n")) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          else if (line.startsWith("data:")) data += line.slice(5).trim();
        }
        try { yield { event, data: data ? JSON.parse(data) : {} }; } catch { /* ignore malformed */ }
      }
    }
  }

  // ------------------------------------------------------------------ sending
  async function send(text, checkin = null) {
    text = (text || "").trim();
    if (state.busy || (!text && !checkin)) return;
    state.busy = true;
    $("#send-btn").disabled = true;
    stopSpeaking();

    if (checkin) {
      const meter = Array.from({ length: 10 }, (_, i) => `<i class="${i < checkin.discomfort ? "on" : ""}"></i>`).join("");
      addMessage("user", "", {
        cls: "checkin",
        html: `<p><strong>Discomfort check-in: ${checkin.discomfort}/10</strong> · ${esc(painWord(checkin.discomfort))}</p>` +
          (checkin.location ? `<p>Where: ${esc(checkin.location)}</p>` : "") +
          (checkin.symptoms ? `<p>${esc(checkin.symptoms)}</p>` : "") + `<div class="meter">${meter}</div>`,
      });
    } else {
      addMessage("user", text);
    }

    const trace = addTrace();
    const bot = addMessage("bot", "", { html: `<span class="typing"><i></i><i></i><i></i></span>` });
    setFace("thinking", "Let me take a look…");
    let answer = "", tools = 0, flagged = false;

    try {
      const resp = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, checkin, history: state.history.slice(-12) }),
      });
      if (!resp.ok) throw new Error((await resp.json().catch(() => ({}))).detail || resp.statusText);

      for await (const { event, data } of sseStream(resp)) {
        if (event === "triage") { flagged = true; showTriage(data); }
        else if (event === "state" && !flagged) setFace(data.face, data.face === "speaking" ? "" : null);
        else if (event === "step") trace.add(data.label, data.detail);
        else if (event === "tool") { tools++; trace.add(data.label, data.summary); }
        else if (event === "token") {
          answer += data.text;
          bot.innerHTML = md(answer);
          if (!flagged) setFace("speaking");
          scrollDown();
        } else if (event === "error") {
          bot.classList.add("error");
          answer = data.message;
          bot.innerHTML = md(answer);
        }
      }
    } catch (err) {
      bot.classList.add("error");
      answer = `I could not reach my backend: ${err.message}`;
      bot.innerHTML = md(answer);
    }

    trace.finish(tools);
    if (!answer) bot.innerHTML = md("I am sorry. I did not find the words. Could you ask me again?");
    const userTurn = checkin ? `My discomfort is ${checkin.discomfort}/10${checkin.location ? ` (${checkin.location})` : ""}. ${checkin.symptoms || ""} ${text}`.trim() : text;
    state.history.push({ role: "user", content: userTurn });
    if (answer && !bot.classList.contains("error")) state.history.push({ role: "assistant", content: answer });

    state.busy = false;
    $("#send-btn").disabled = false;
    if (!flagged) setFace("idle", "");
    if (state.tts && answer && !bot.classList.contains("error")) speak(answer, flagged);
    loadPatient();
  }

  // ------------------------------------------------------------------ composer
  const input = $("#input");
  input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 160) + "px"; });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#composer").requestSubmit(); } });
  $("#composer").addEventListener("submit", (e) => { e.preventDefault(); const t = input.value; input.value = ""; input.style.height = "auto"; send(t); });

  // ------------------------------------------------------------------ discomfort scale
  const WORDS = ["", "Barely noticeable", "Mild", "Mild", "Moderate", "Moderate", "Distracting", "Strong", "Severe", "Very severe", "Worst imaginable"];
  const painWord = (n) => WORDS[n] || "";
  function painFace(n) {
    // mouth curves from smile (1) to frown (10), with brows furrowing at the top end
    const curve = 6 - (n - 1) * (12 / 9);
    const brow = n >= 7 ? `<path d="M10 11l4 1.5M24 11l-4 1.5"/>` : "";
    const color = n <= 3 ? "#3f9a6b" : n <= 6 ? "#c9821b" : "#c8323a";
    return `<svg viewBox="0 0 34 34" style="color:${color}"><circle cx="17" cy="17" r="15"/><circle cx="12" cy="15" r="1.4" fill="currentColor"/><circle cx="22" cy="15" r="1.4" fill="currentColor"/>${brow}<path d="M11 ${23 - curve / 2} Q17 ${23 + curve} 23 ${23 - curve / 2}"/></svg>`;
  }
  const pain = $("#pain");
  function updatePain() {
    const n = +pain.value;
    $("#pain-out").textContent = n;
    $("#scale-word").textContent = painWord(n);
    $("#scale-face").innerHTML = painFace(n);
  }
  pain.addEventListener("input", updatePain);
  updatePain();

  function toggleScale(open) {
    const panel = $("#scale-panel");
    const show = open ?? panel.classList.contains("hidden");
    panel.classList.toggle("hidden", !show);
    $("#scale-btn").setAttribute("aria-pressed", String(show));
    if (show) { setFace("listening", "On a scale of 1 to 10, how would you rate your discomfort?"); pain.focus(); }
    else if (!state.busy) setFace("idle", "");
  }
  $("#scale-btn").onclick = () => toggleScale();
  $("#scale-close").onclick = () => toggleScale(false);
  $("#loc-row").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-loc]");
    if (!b) return;
    const on = b.getAttribute("aria-pressed") !== "true";
    $("#loc-row").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", "false"));
    b.setAttribute("aria-pressed", String(on));
    state.location = on ? b.dataset.loc : "";
  });
  $("#send-checkin").onclick = () => {
    const checkin = { discomfort: +pain.value, location: state.location, symptoms: $("#symptoms").value.trim() };
    $("#symptoms").value = "";
    toggleScale(false);
    send("", checkin);
  };

  // ------------------------------------------------------------------ sidebar
  const fmtDate = (d) => { if (!d) return ""; const x = new Date(d + (d.length === 10 ? "T12:00:00" : "")); return isNaN(x) ? d : x.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }); };
  const fill = (sel, items, render, emptyText) => {
    const box = $(sel);
    box.innerHTML = items && items.length ? items.map(render).join("") : `<span class="empty">${emptyText}</span>`;
  };

  async function loadPatient() {
    try {
      const d = await (await fetch("/api/patient")).json();
      const p = d.patient;
      $("#p-name").textContent = p.name;
      $("#p-initial").textContent = (p.first_name || "?")[0];
      $("#p-meta").textContent = [p.age != null ? `${p.age} y/o` : "", p.gender, p.birth_date ? `DOB ${p.birth_date}` : ""].filter(Boolean).join(" · ");
      if (!state.greeted) { state.greeted = true; setFace("idle", `Hello, ${p.first_name}. I am Baymax, your personal healthcare companion.`); }

      fill("#vitals", d.vitals, (v) => `<div class="vital"><div class="k">${esc(v.name)}</div><div class="v ${v.flag ? "flag" : ""}">${esc(v.value)}</div><div class="d">${fmtDate(v.date)}</div></div>`, "No vitals on file");
      fill("#allergies", d.allergies, (a) => `<span class="chip allergy ${a.criticality === "high" ? "high" : ""}" title="${esc(a.reactions.join("; "))}">${esc(a.substance.replace(/\s*\(substance\)/, ""))}</span>`, "No known allergies");
      fill("#meds", d.medications, (m) => `<li>${esc(m.medication)}<span class="sub">${esc(m.instructions)}</span></li>`, "No active medications");
      fill("#conditions", d.conditions, (c) => `<span class="chip" title="since ${esc(c.since)}">${esc(c.condition)}</span>`, "None recorded");
      fill("#labs", d.abnormal_labs, (l) => `<li>${esc(l.name)} <span class="val">${esc(l.value)}</span><span class="badge ${l.flag === "LOW" ? "low" : ""}">${esc(l.flag)}</span><span class="sub">${l.reference_range ? `ref ${esc(l.reference_range)} · ` : ""}${fmtDate(l.date)}${l.source ? " · uploaded" : ""}</span></li>`, "All recent labs in range");
      fill("#checkins", d.checkins, (c) => `<li><span class="val">${c.discomfort_0_10}/10</span> ${esc(c["Body location"] || "")}<span class="sub">${esc(c.date)}${c.Symptoms ? " · " + esc(c.Symptoms) : ""}</span></li>`, "No check-ins yet");
      fill("#docs", d.documents, (x) => `<li>📄 ${esc(x.title)}<span class="sub">${fmtDate(x.date)}</span></li>`, "");
    } catch {
      $("#p-name").textContent = "Backend not reachable";
    }
  }

  async function checkHealth() {
    try {
      const h = await (await fetch("/api/health")).json();
      state.health = h;
      $("#llm-dot").className = "dot " + (h.llm_online ? "ok" : "bad");
      $("#llm-status").textContent = h.llm_online ? `${h.model} · ${new URL(h.base_url).port === "11434" ? "Ollama" : "LM Studio"}` : "Local model offline: start Ollama or LM Studio";
      $("#mic-btn").title = h.local_stt ? "Voice input (local Whisper)" : "Voice input (browser speech recognition)";
    } catch {
      $("#llm-dot").className = "dot bad";
      $("#llm-status").textContent = "Backend offline";
    }
  }

  // ------------------------------------------------------------------ uploads
  const dz = $("#dropzone");
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("over"); }));
  dz.addEventListener("drop", (e) => uploadFiles(e.dataTransfer.files));
  // also accept drops anywhere on the page
  document.addEventListener("dragover", (e) => e.preventDefault());
  document.addEventListener("drop", (e) => { if (!dz.contains(e.target)) { e.preventDefault(); if (e.dataTransfer.files.length) uploadFiles(e.dataTransfer.files); } });
  $("#file-input").addEventListener("change", (e) => { uploadFiles(e.target.files); e.target.value = ""; });

  async function uploadFiles(files) {
    for (const f of files) {
      dz.classList.add("busy");
      setFace("thinking", `Reading ${f.name}…`);
      toast(`Reading ${f.name}…`);
      try {
        const fd = new FormData();
        fd.append("file", f);
        const r = await fetch("/api/upload", { method: "POST", body: fd });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || r.statusText);
        toast(d.message);
        const labs = (d.labs || []).map((l) => `- **${l.name}**: ${l.value}${l.flag ? ` (${l.flag})` : ""}`).join("\n");
        addMessage("bot", `I have added **${f.name}** to your record.${labs ? "\n\n" + labs + "\n\nWould you like me to explain these results?" : ""}`);
        if (d.kind === "fhir") { state.history = []; state.greeted = false; }
      } catch (err) {
        toast(`Upload failed: ${err.message}`);
      }
      dz.classList.remove("busy");
      setFace("idle", "");
    }
    loadPatient();
  }

  $("#reset-btn").onclick = async () => {
    if (!confirm("Reset to the sample patient? Uploaded reports and check-ins will be removed.")) return;
    await fetch("/api/reset", { method: "POST" });
    state.history = []; state.greeted = false;
    chat.innerHTML = ""; main.classList.remove("chatting"); showSuggestions();
    loadPatient();
  };

  // ------------------------------------------------------------------ voice: speech-to-text
  const mic = $("#mic-btn");
  let recorder = null, recognition = null;

  mic.onclick = async () => {
    if (recorder || recognition) return stopListening();
    stopSpeaking();
    if (state.health?.local_stt) return startWhisper();
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) return toast("Voice input needs local Whisper (see README) or a browser with speech recognition.");
    if (!localStorage.getItem("baymax.sr-ok") &&
        !confirm("Local Whisper is not installed, so voice input will use your browser's built-in speech recognition, which may send audio to the browser vendor's servers. Continue?\n\nFor fully on-device voice, install requirements-voice.txt.")) return;
    localStorage.setItem("baymax.sr-ok", "1");
    recognition = new SR();
    recognition.lang = "en-US"; recognition.interimResults = true; recognition.continuous = false;
    let final = "";
    recognition.onresult = (e) => {
      let interim = "";
      for (const r of e.results) (r.isFinal ? (final = r[0].transcript) : (interim += r[0].transcript));
      input.value = final || interim;
    };
    recognition.onend = () => { const t = input.value; recognition = null; mic.classList.remove("recording"); setFace("idle", ""); if (final) { input.value = ""; send(t); } };
    recognition.onerror = (e) => toast(`Speech recognition: ${e.error}`);
    recognition.start();
    mic.classList.add("recording");
    setFace("listening", "I am listening.");
  };

  async function startWhisper() {
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch { return toast("Microphone permission was denied."); }
    const chunks = [];
    recorder = new MediaRecorder(stream);
    recorder.ondataavailable = (e) => chunks.push(e.data);
    recorder.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      recorder = null; mic.classList.remove("recording");
      setFace("thinking", "Transcribing…");
      const blob = new Blob(chunks, { type: chunks[0]?.type || "audio/webm" });
      const fd = new FormData();
      fd.append("file", blob, blob.type.includes("mp4") ? "speech.mp4" : "speech.webm");
      try {
        const r = await fetch("/api/transcribe", { method: "POST", body: fd });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail);
        setFace("idle", "");
        if (d.text) send(d.text); else toast("I did not catch that. Could you try again?");
      } catch (err) { setFace("idle", ""); toast(`Transcription failed: ${err.message}`); }
    };
    recorder.start();
    mic.classList.add("recording");
    setFace("listening", "I am listening. Tap the microphone again when you are done.");
  }

  function stopListening() {
    if (recorder) recorder.stop();
    if (recognition) recognition.stop();
  }

  // ------------------------------------------------------------------ voice: text-to-speech
  const ttsBtn = $("#tts-toggle");
  ttsBtn.setAttribute("aria-pressed", String(state.tts));
  ttsBtn.onclick = () => {
    state.tts = !state.tts;
    localStorage.setItem("baymax.tts", state.tts ? "1" : "0");
    ttsBtn.setAttribute("aria-pressed", String(state.tts));
    if (!state.tts) stopSpeaking();
    toast(state.tts ? "I will speak my replies." : "Voice replies off.");
  };
  let audio = null;
  const plain = (t) => t.replace(/[*_`#>]/g, "").replace(/^\s*[-•]\s+/gm, "").replace(/\s+/g, " ").trim();

  async function speak(text, flagged) {
    const say = plain(text);
    const done = () => { if (!flagged && !state.busy) setFace("idle", ""); };
    if (!flagged) setFace("speaking");
    if (state.health?.local_tts) {
      try {
        const r = await fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: say }) });
        if (!r.ok) throw new Error();
        audio = new Audio(URL.createObjectURL(await r.blob()));
        audio.onended = done;
        return audio.play();
      } catch { /* fall back to system voice */ }
    }
    if (!("speechSynthesis" in window)) return done();
    const u = new SpeechSynthesisUtterance(say);
    // macOS system voices run on-device. Prefer a calm English voice if present.
    const voices = speechSynthesis.getVoices();
    u.voice = voices.find((v) => /Daniel|Aaron|Evan|Alex/.test(v.name) && v.localService) || voices.find((v) => v.lang.startsWith("en") && v.localService) || null;
    u.rate = 0.92; u.pitch = 1.0;
    u.onend = done;
    speechSynthesis.speak(u);
  }
  function stopSpeaking() {
    if (audio) { audio.pause(); audio = null; }
    if ("speechSynthesis" in window) speechSynthesis.cancel();
  }

  // ------------------------------------------------------------------ misc
  let toastTimer;
  function toast(msg) {
    const t = $("#toast");
    t.textContent = msg; t.classList.remove("hidden");
    clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add("hidden"), 3800);
  }
  $("#toggle-sidebar").onclick = () => $("#sidebar").classList.toggle("open");

  showSuggestions();
  loadPatient();
  checkHealth();
  setInterval(checkHealth, 60000);
})();
