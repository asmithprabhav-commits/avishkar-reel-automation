/* Avishkar Video Generator: the website. Plain JavaScript, no build step, talks to /api/v1 on this computer. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const S = { styles: [], voices: [], settings: null, engine: null, health: null, timers: [], view: 0 };

const SAMPLES = {
  "Revenue leak": "Your clinic runs on five different tools. None of them talk to each other. Leads slip through, bookings double up, and follow-ups get forgotten. Avishkar connects the tools you already pay for. No rip-and-replace. Get your free practice audit.",
  "Front desk": "The phone rings while your front desk is with a patient. A new lead waits in another inbox. A reminder never goes out. Avishkar makes your EMR, CRM, booking and phones work as one. Your team gets back to patients.",
  "Plain answers": "Most medspas don't need more software. They need the software they have to work together. Avishkar builds one layer that connects your systems. Private by design, your practice data never trains other practices. Book a 30-minute conversation. No slide deck.",
  "Notes example": "- Dr. Meera Rao joins the Pune clinic on 14 March\n- first consultation is 30% off for new clients\n- appointments run Monday to Saturday, 10 am to 6 pm",
};

// ------------------------------------------------------------------ plumbing

async function api(path, { method = "GET", body } = {}) {
  const opts = { method };
  if (body !== undefined) { opts.headers = { "Content-Type": "application/json" }; opts.body = JSON.stringify(body); }
  const r = await fetch(path, opts);
  let j = null;
  try { j = await r.json(); } catch { /* not JSON */ }
  if (!r.ok) throw (j || { error: `The server answered ${r.status}.` });
  return j;
}

function toast(text, kind = "") {
  const t = $("#toast");
  t.textContent = text; t.className = `toast show ${kind}`;
  clearTimeout(toast.t); toast.t = setTimeout(() => { t.className = "toast"; }, 3800);
}

function errText(e) { return (e && e.error ? e.error : String(e || "Something went wrong.")) + (e && e.hint ? `\n\n${e.hint}` : ""); }
function every(ms, fn) { const id = setInterval(fn, ms); S.timers.push(id); return id; }
function styleOf(slug) { return S.styles.find((s) => s.slug === slug) || S.styles[0]; }
function fmtSecs(s) { return s == null ? "" : `${Number(s).toFixed(1)} s`; }
function fmtDate(iso) {
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}
function claudeOn() { return S.settings && S.settings.settings.claude === "claude-code" && S.settings.claude_cli_found; }
function studioReady() { return claudeOn() && S.engine && S.engine.ready; }

function thumbImg(slug, cls = "") {
  return `<img src="/api/v1/styles/${encodeURIComponent(slug)}/preview.jpg" alt="" loading="lazy" class="${cls}">`;
}
function wireThumbs(root) {
  $$(".thumb img", root).forEach((img) => {
    const done = () => { img.classList.add("ready"); img.parentElement.classList.add("loaded"); };
    if (img.complete && img.naturalWidth) done(); else img.addEventListener("load", done, { once: true });
  });
}

async function refreshStatus() {
  try {
    [S.settings, S.engine] = await Promise.all([api("/api/v1/settings"), api("/api/v1/engine")]);
  } catch { /* the page still works offline */ }
  const st = $("#navstatus");
  if (!S.settings) return;
  const s = S.settings.settings;
  if (s.claude === "off") st.innerHTML = `<span class="dot"></span>Claude off`;
  else if (!S.settings.claude_cli_found) st.innerHTML = `<span class="dot bad"></span>Claude Code not found`;
  else st.innerHTML = `<span class="dot ok"></span>${esc(s.claude_model)}`;
}

// ------------------------------------------------------------------ router

const ROUTES = { "": viewHome, studio: viewStudio, videos: viewVideos, styles: viewStyles, settings: viewSettings };

async function route() {
  S.timers.forEach(clearInterval); S.timers = [];
  const token = ++S.view;
  const [name, arg] = location.hash.replace(/^#\/?/, "").split("/");
  $$("[data-nav]").forEach((a) => a.classList.toggle("on", a.dataset.nav === name));
  $("#nav").classList.remove("open");
  const view = $("#view");
  view.innerHTML = "";
  window.scrollTo(0, 0);
  try { await (ROUTES[name] || viewHome)(view, arg ? decodeURIComponent(arg) : null, token); }
  catch (e) { view.innerHTML = `<div class="wrap"><div class="alert err">${esc(errText(e))}</div></div>`; }
}

// ------------------------------------------------------------------ home

function viewHome(el) {
  const show = ["popart", "papercut", "lofi"];
  el.innerHTML = `
  <section class="hero"><div class="wrap hero-grid">
    <div>
      <span class="eyebrow"><b>New</b> Claude Studio animates your script in code</span>
      <h1>Your words, <span class="script">animated.</span></h1>
      <div class="cta-row">
        <a class="btn btn-lime" href="#/studio">Create a video →</a>
        <a class="btn btn-dark" href="#/styles">Browse the 18 styles</a>
      </div>
      <div class="facts">
        <div><b>18</b><span>animation styles</span></div>
        <div><b>9:16</b><span>1080×1920 reels</span></div>
      </div>
    </div>
    <div class="fan">${show.map((s) => `<div class="phone"><div class="screen">${thumbImg(s)}<span class="chip">${esc(styleOf(s)?.name || s)}</span></div></div>`).join("")}</div>
  </div></section>

  <section class="section tight"><div class="wrap">
    <div class="steps"><h2>Three steps to a reel</h2>
      <div class="step"><span class="num">01</span><div><b>Write</b><span>a script or notes</span></div></div>
      <div class="step"><span class="num">02</span><div><b>Pick a style</b><span>18 looks, 7 voices</span></div></div>
      <div class="step"><span class="num">03</span><div><b>Generate</b><span>download and approve</span></div></div>
    </div>
  </div></section>

  <section class="section"><div class="wrap">
    <div class="section-head"><h2>Two ways to <span class="script">make it</span></h2></div>
    <div class="engines">
      <div class="engine-card light"><h3>Quick preview</h3>
        <p>Claude plans the scenes. The generator then draws and animates them on this computer, with talking characters in your chosen style.</p>
        <ul><li>Good for drafts and fast iteration</li><li>Falls back to offline planning if Claude is unavailable</li><li>Works with no internet</li></ul></div>
      <div class="engine-card dark"><h3>Claude Studio</h3>
        <p>Claude writes the whole animation in code, in the real style, timed to your voice-over. The generator renders it and adds the captions.</p>
        <ul><li>Hand-built look from the toonshorts style kit</li><li>Uses your Claude Code login, no API key</li><li>Needs Node.js and Chrome or Edge (see Settings)</li></ul></div>
    </div>
  </div></section>

  <section class="section"><div class="wrap">
    <div class="section-head"><h2>Pick a look</h2><a class="btn btn-ghost btn-sm" href="#/styles">All styles →</a></div>
    <div class="gallery">${S.styles.map((s) => `<a class="tile" href="#/studio" data-style="${esc(s.slug)}"><div class="thumb">${thumbImg(s.slug)}</div><div class="name">${esc(s.name)}</div><div class="grp">${esc(s.group)}</div></a>`).join("")}</div>
  </div></section>

  <section class="section"><div class="wrap"><div class="band">
    <div><h2>Make your first reel in the next minute.</h2><p>Paste a paragraph, pick a style, press Generate.</p></div>
    <a class="btn btn-lime" href="#/studio">Open the Studio →</a>
  </div></div></section>`;
  $$("[data-style]", el).forEach((a) => a.addEventListener("click", () => localStorage.setItem("reelStyle", a.dataset.style)));
  wireThumbs(el);
}

// ------------------------------------------------------------------ studio

function effortOpts(selected) {
  return ["", ...(S.settings?.efforts || [])].map((e) => `<option value="${e}" ${e === (selected || "") ? "selected" : ""}>${e || "Default"}</option>`).join("");
}

function studioForm() {
  const s = S.settings?.settings || {};
  const groups = {};
  S.styles.forEach((st) => { (groups[st.group] = groups[st.group] || []).push(st); });
  const styleOpts = Object.entries(groups).map(([g, list]) =>
    `<optgroup label="${esc(g)}">${list.map((st) => `<option value="${esc(st.slug)}">${esc(st.name)}</option>`).join("")}</optgroup>`).join("");
  const voiceOpts = S.voices.map((v) => `<option value="${esc(v.id)}">${esc(v.name)}</option>`).join("");
  const models = [...new Set([s.claude_model, ...(S.settings?.model_suggestions || [])].filter(Boolean))];
  const modelOpts = models.map((m) => `<option value="${esc(m)}" ${m === s.claude_model ? "selected" : ""}>${esc(m)}</option>`).join("");
  return `
  <div class="wrap page-head"><div><span class="mono muted">Studio</span><h1>Make a reel</h1>
    <p>Write the words, choose how it looks and sounds, and generate. Previews are labelled in the picture until you approve them.</p></div>
    <a class="btn btn-ghost btn-sm" href="#/studio" id="newbtn">+ New video</a></div>
  <div class="wrap studio">
    <section>
      <div class="panel">
        <div class="panel-title"><span class="num">01</span>Your script</div>
        <div class="drop" id="drop"><textarea id="text" placeholder="Paste or type the words for your reel… (or drop a .txt / .md file here)"></textarea></div>
        <div class="meta"><span><b id="words">0</b> words</span><span>≈ <b id="secs">0</b> s</span><span><b id="beats">0</b> scenes</span>
          <label class="filebtn">Open a file<input type="file" id="file" accept=".txt,.md" hidden></label></div>
        <div class="chips">${Object.keys(SAMPLES).map((k) => `<button class="chip-btn" data-sample="${esc(k)}">${esc(k)}</button>`).join("")}</div>
      </div>
      <div class="panel">
        <div class="panel-title"><span class="num">02</span>Look and sound</div>
        <div class="stylepick field">
          <div class="thumb" id="stylethumb"></div>
          <div><label class="f" for="style">Style</label><select id="style">${styleOpts}</select>
            <div class="hint" id="stylehint"></div></div>
        </div>
        <div class="grid2">
          <div class="field"><label class="f" for="voice">Voice</label><select id="voice">${voiceOpts}</select>
            <div class="hint">Local voice: the words never leave this computer.</div></div>
          <div class="field"><label class="f">Mode</label>
            <div class="seg" id="mode"><button data-v="script" class="on">Exact script</button><button data-v="notes">From notes</button></div>
            <div class="hint" id="modehint">Every word is spoken exactly as written.</div></div>
        </div>
        <div class="field"><label class="f" for="target">Length in seconds (optional)</label>
          <input id="target" type="number" min="3" step="1" placeholder="Auto: fits the speech">
          <div class="hint">Never cuts words. If they won't fit, it tells you what length would.</div></div>
      </div>
      <div class="panel">
        <div class="panel-title"><span class="num">03</span>Generate</div>
        <div class="engine-pick field" id="engine">
          <button class="engine-opt" data-v="quick"><b>Quick preview</b><span>${claudeOn() && s.plan_with_claude ? "Claude plans the scenes; the art is drawn on this computer." : "Planned and drawn offline on this computer."}</span></button>
          <button class="engine-opt" data-v="studio"><b>Claude Studio</b><span id="studionote">Claude animates it in code, in the real style.</span></button>
        </div>
        <div class="grid2">
          <div class="field"><label class="f" for="model">Claude model</label><select id="model" ${claudeOn() ? "" : "disabled"}>${modelOpts}</select></div>
          <div class="field"><label class="f" for="effort">Effort</label><select id="effort" ${claudeOn() ? "" : "disabled"}>${effortOpts(s.default_effort)}</select>
            <div class="hint">Higher effort thinks longer and uses more of your Claude plan.</div></div>
        </div>
        <button class="btn btn-lime btn-block go" id="go">Generate video</button>
        <div class="alert" id="msg" hidden></div>
      </div>
      <div class="panel" id="draftcard" hidden>
        <div class="panel-title">Script check<span class="state right" id="status"></span></div>
        <div id="draft"></div>
      </div>
    </section>
    <aside class="side">
      <div class="stage"><div class="screen-lg" id="screen"><div class="empty"><div class="big">your reel</div>It will play here.</div></div></div>
      <div class="actions">
        <a class="btn btn-ghost btn-sm" id="dl" aria-disabled="true" download>Download MP4</a>
        <a class="btn btn-ghost btn-sm" id="srt" aria-disabled="true" target="_blank">Captions (SRT)</a>
        <button class="btn btn-ghost btn-sm" id="accept" disabled>Accept draft</button>
        <button class="btn btn-dark btn-sm" id="approve" disabled>Approve video</button>
        <button class="btn btn-lime btn-sm" id="save" disabled style="grid-column:1/-1">Save to Google Drive</button>
      </div>
      <dl class="details" id="details"></dl>
      <details class="notes" id="notes" hidden><summary>Notes for the reviewer</summary><ul id="notelist"></ul></details>
    </aside>
  </div>`;
}

function viewStudio(el, jobId, token) {
  el.innerHTML = studioForm();
  const s = S.settings?.settings || {};
  let mode = "script", engine = s.default_engine || "quick", job = null;

  // --- form behaviour
  const setStyle = (slug) => {
    const st = styleOf(slug); if (!st) return;
    $("#style").value = st.slug;
    $("#stylethumb").innerHTML = thumbImg(st.slug);
    $("#stylehint").innerHTML = `${esc(st.looks_like)}. <b>Suits:</b> ${esc(st.suits)}.`;
  };
  $("#style").addEventListener("change", () => { localStorage.setItem("reelStyle", $("#style").value); setStyle($("#style").value); });
  setStyle(localStorage.getItem("reelStyle") || s.default_style || "avishkar");
  $("#voice").value = localStorage.getItem("reelVoice") || s.default_voice || "af_heart";
  $("#voice").addEventListener("change", () => localStorage.setItem("reelVoice", $("#voice").value));

  const count = () => {
    const t = $("#text").value.trim();
    const words = t ? t.split(/\s+/).length : 0;
    const beats = t ? (mode === "notes" ? t.split(/\n/).filter((l) => l.trim()).length : (t.match(/[^.!?]+[.!?]+|[^.!?]+$/g) || []).length) : 0;
    $("#words").textContent = words; $("#beats").textContent = beats;
    $("#secs").textContent = words ? Math.round(words / 2.9 + 0.35 * Math.max(0, beats - 1) + 0.9) : 0;
  };
  const setMode = (v) => {
    mode = v;
    $$("#mode button").forEach((b) => b.classList.toggle("on", b.dataset.v === v));
    $("#modehint").textContent = v === "script" ? "Every word is spoken exactly as written."
      : (claudeOn() ? "Claude drafts one line per point and keeps names and numbers. Review it, then accept." : "One line per point; names and numbers are kept. Review it, then accept.");
    count();
  };
  $$("#mode button").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.v)));
  $("#text").addEventListener("input", count);
  $$("[data-sample]").forEach((b) => b.addEventListener("click", () => {
    $("#text").value = SAMPLES[b.dataset.sample]; setMode(b.dataset.sample === "Notes example" ? "notes" : "script");
  }));
  const loadFile = async (f) => { if (f) { $("#text").value = await f.text(); count(); } };
  $("#file").addEventListener("change", (e) => loadFile(e.target.files[0]));
  const drop = $("#drop");
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); loadFile(e.dataTransfer.files[0]); });

  const setEngine = (v) => {
    if (v === "studio" && !studioReady()) v = "quick";
    engine = v;
    $$("#engine .engine-opt").forEach((b) => b.classList.toggle("on", b.dataset.v === v));
  };
  const studioBtn = $('#engine [data-v="studio"]');
  if (!studioReady()) {
    studioBtn.classList.add("off");
    $("#studionote").innerHTML = !claudeOn() ? `Needs the Claude connection. <a href="#/settings">Set it up</a>.`
      : `Needs ${esc((S.engine?.missing || []).join(", ") || "setup")}. <a href="#/settings">Open Settings</a>.`;
  }
  $$("#engine .engine-opt").forEach((b) => b.addEventListener("click", () => { if (!b.classList.contains("off")) setEngine(b.dataset.v); }));
  setEngine(engine);

  const say = (text, kind = "") => { const m = $("#msg"); m.hidden = !text; m.className = `alert ${kind}`; m.textContent = text; };

  // --- results
  const show = (j) => {
    job = j;
    $("#draftcard").hidden = false;
    $("#status").textContent = j.status === "accepted" ? "Accepted" : "Draft: review it";
    $("#status").className = `state right ${j.status === "accepted" ? "rendered" : ""}`;
    let h = `<table class="lines">${j.lines.map((l) => `<tr><td class="id">${esc(l.id)}</td><td>${esc(l.text)}</td><td class="src">from ${esc(l.sources)}</td></tr>`).join("")}</table>`;
    if (j.issues.length) h += `<div class="alert">${j.issues.map(esc).join("<br>")}</div>`;
    $("#draft").innerHTML = h;

    const task = j.task, running = task && (task.state === "queued" || task.state === "running");
    const scr = $("#screen");
    if (running) {
      const pct = Math.round((task.progress || 0) * 100);
      const stage = task.state === "queued" ? (task.queue_position > 1 ? `Waiting: ${task.queue_position - 1} video(s) ahead` : "Starting…") : task.stage;
      scr.innerHTML = `<div class="progress"><span class="mono" style="color:var(--muted-on-dark)">${task.engine === "studio" ? "Claude Studio" : "Quick preview"} · ${esc(fmtSecs(task.elapsed))}</span>
        <div class="pct">${pct}%</div><div class="stg">${esc(stage)}</div><div class="bar"><i style="width:${pct}%"></i></div>
        <ul class="log">${(task.log || []).slice(-7).map((l) => `<li>${esc(l.text)}</li>`).join("")}</ul>
        <button class="btn btn-pill btn-sm" id="cancel" style="margin-top:18px">Cancel</button></div>`;
      $("#cancel").addEventListener("click", async () => {
        try { show(await api(`/api/v1/jobs/${j.job_id}/cancel`, { method: "POST", body: {} })); toast("Cancelling…"); } catch (e) { toast(errText(e), "err"); }
      });
    } else if (j.video) {
      if (!$("video", scr) || scr.dataset.src !== j.video + j.revision + (j.task?.finished || "")) {
        scr.innerHTML = `<video controls playsinline poster="${esc(j.poster)}"></video>`;
        $("video", scr).src = `${j.video}?t=${Date.now()}`;
        scr.dataset.src = j.video + j.revision + (j.task?.finished || "");
      }
    } else if (task && task.state === "failed") {
      scr.innerHTML = `<div class="empty"><div class="big">not this time</div>The video could not be made. See the message on the left.</div>`;
    }
    if (task && task.state === "failed") say(errText(task), "err");
    else if (task && task.state === "cancelled") say("Cancelled.");
    else if (task && task.state === "done") say(j.approved ? "Approved. This exact video is cleared for export." : "Your reel is ready. Press play.", "ok");
    else if (!running) say("");

    const ready = !!j.video && !running;
    for (const [id, url] of [["dl", j.video], ["srt", j.srt]]) {
      const a = $(`#${id}`); a.href = url || "#"; a.setAttribute("aria-disabled", ready ? "false" : "true");
    }
    $("#save").disabled = !ready || !!j.saved_to;
    $("#save").textContent = j.saved_to ? "Saved to Google Drive ✓" : "Save to Google Drive";
    $("#accept").disabled = running || j.status === "accepted";
    $("#approve").disabled = !ready || j.approved;
    $("#approve").textContent = j.approved ? "Approved ✓" : "Approve video";
    const rows = [["Style", j.style_name], ["Made with", j.engine === "studio" ? "Claude Studio" : "Quick preview"],
      ["Length", fmtSecs(j.duration)], ["Planner", j.planner], ["Model", j.model && j.model + (j.effort ? ` · ${j.effort}` : "")], ["Revision", `r${j.revision} · ${j.status}`], ["Saved to", j.saved_to]];
    $("#details").innerHTML = rows.filter((r) => r[1]).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
    const notes = (j.notes || []).filter((n) => !/^Creative quality/.test(n));
    $("#notes").hidden = !notes.length;
    $("#notelist").innerHTML = notes.map((n) => `<li>${esc(n)}</li>`).join("");
    return running;
  };

  const poll = async () => {
    if (token !== S.view || !jobId) return;
    try {
      const j = await api(`/api/v1/jobs/${encodeURIComponent(jobId)}`);
      if (token !== S.view) return;
      if (!show(j)) { S.timers.forEach(clearInterval); S.timers = []; }
    } catch (e) { say(errText(e), "err"); }
  };

  $("#go").addEventListener("click", async () => {
    if (!$("#text").value.trim()) { say("Write or paste a script first.", "err"); $("#text").focus(); return; }
    const t = $("#target").value;
    $("#go").disabled = true; say("");
    try {
      const j = await api("/api/v1/jobs", { method: "POST", body: { text: $("#text").value, mode, voice: $("#voice").value, style: $("#style").value, engine, target_seconds: t ? Number(t) : null, model: $("#model").value, effort: $("#effort").value } });
      location.hash = `#/studio/${j.job_id}`;
    } catch (e) { say(errText(e), "err"); $("#go").disabled = false; }
  });
  $("#accept").addEventListener("click", async () => {
    try { show(await api(`/api/v1/jobs/${job.job_id}/accept`, { method: "POST", body: {} })); every(1500, poll); toast("Accepted. Making the final version…"); }
    catch (e) { say(errText(e), "err"); }
  });
  $("#save").addEventListener("click", async () => {
    $("#save").disabled = true;
    try { await api(`/api/v1/jobs/${job.job_id}/save`, { method: "POST", body: {} }); toast("Saved to your Google Drive folder."); poll(); }
    catch (e) { say(errText(e), "err"); $("#save").disabled = false; }
  });
  $("#approve").addEventListener("click", async () => {
    try { const r = await api(`/api/v1/jobs/${job.job_id}/approve`, { method: "POST", body: {} }); toast(`Approved video ${r.render_digest.slice(0, 10)}…`); poll(); }
    catch (e) { say(errText(e), "err"); }
  });

  count();
  if (jobId) {
    api(`/api/v1/jobs/${encodeURIComponent(jobId)}`).then((j) => {
      if (token !== S.view) return;
      $("#text").value = j.text; setMode(j.mode); setStyle(j.style); if (j.voice) $("#voice").value = j.voice;
      if (j.engine === "studio" && studioReady()) setEngine("studio"); else setEngine("quick");
      if (j.model) { if (![...$("#model").options].some((o) => o.value === j.model)) $("#model").add(new Option(j.model, j.model)); $("#model").value = j.model; }
      if (j.effort != null) $("#effort").value = j.effort;
      if (show(j)) every(1500, poll);
    }).catch((e) => say(errText(e), "err"));
  }
}

// ------------------------------------------------------------------ generated videos

async function viewVideos(el, _arg, token) {
  el.innerHTML = `<div class="wrap page-head"><div><span class="mono muted">Generated videos</span><h1>Generated videos</h1>
    <p>Videos go to Google Drive only when you press Save.</p></div>
    ${S.settings?.settings.drive_link ? `<a class="btn btn-ghost btn-sm" href="${esc(S.settings.settings.drive_link)}" target="_blank" rel="noopener noreferrer">Open Google Drive folder ↗</a>` : ""}</div>
    <div class="wrap"><div class="vids" id="vids"></div></div>`;
  const list = (await api("/api/v1/jobs")).filter((x) => x.poster)
    .map((x) => ({ ...x, video: x.video || x.poster.replace("poster.jpg", "reel.mp4") }));
  if (token !== S.view) return;
  $("#vids").innerHTML = list.length ? list.map((x) => `
    <figure class="vid"><video controls playsinline preload="none" poster="${esc(x.poster)}" src="${esc(x.video)}"></video>
      <figcaption><a href="#/studio/${esc(x.id)}">${esc(x.title)}</a>
        <button class="btn btn-ghost btn-sm btn-block" data-save="${esc(x.id)}" ${x.saved_to ? "disabled" : ""}>${x.saved_to ? "Saved ✓" : "Save to Google Drive"}</button></figcaption></figure>`).join("")
    : `<div class="blank"><span class="script">nothing yet</span>Finished videos appear here. <a href="#/studio">Make the first one</a>.</div>`;
  $$("[data-save]", el).forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try { await api(`/api/v1/jobs/${b.dataset.save}/save`, { method: "POST", body: {} }); b.textContent = "Saved ✓"; }
    catch (e) { toast(errText(e), "err"); b.disabled = false; }
  }));
}

// ------------------------------------------------------------------ styles

function viewStyles(el) {
  el.innerHTML = `<div class="wrap page-head"><div><span class="mono muted">Styles</span><h1>18 ways to tell it</h1>
    <p>The Avishkar mascots plus the 17 toonshorts animation styles. Quick previews draw an offline version of each look; Claude Studio builds the real one in code.</p></div></div>
    <div class="wrap style-list">${S.styles.map((s) => `
      <div class="style-row"><div class="thumb">${thumbImg(s.slug)}</div>
        <div><span class="mono muted">${esc(s.group)}</span><h3>${esc(s.name)}</h3>
          <p>${esc(s.looks_like)}.</p><p><b>Suits:</b> ${esc(s.suits)}.</p>
          <button class="btn btn-ghost btn-sm" data-use="${esc(s.slug)}">Use this style</button></div></div>`).join("")}</div>`;
  $$("[data-use]", el).forEach((b) => b.addEventListener("click", () => { localStorage.setItem("reelStyle", b.dataset.use); location.hash = "#/studio"; }));
}

// ------------------------------------------------------------------ settings

async function viewSettings(el, _arg, token) {
  await refreshStatus();
  const data = S.settings, s = data.settings;
  const styleOpts = S.styles.map((st) => `<option value="${esc(st.slug)}">${esc(st.name)}</option>`).join("");
  const voiceOpts = S.voices.map((v) => `<option value="${esc(v.id)}">${esc(v.name)}</option>`).join("");
  el.innerHTML = `<div class="wrap page-head"><div><span class="mono muted">Settings</span><h1>Settings</h1>
    <p>How the generator reaches Claude, the Claude Studio engine on this computer, and the defaults the Studio starts with.</p></div></div>
    <div class="wrap settings">
      <div class="panel">
        <div class="panel-title">Claude connection</div>
        <div class="status-row" id="cstatus"></div>
        <div class="field"><label class="f">Connect through</label>
          <div class="seg" id="cmode"><button data-v="claude-code">Claude Code login</button><button data-v="off">Off (offline only)</button></div>
          <div class="hint">Uses the account Claude Code is logged in to on this computer: no API key, no per-call charges. Claude Studio and notes drafting count against your Claude plan's usage.</div></div>
        <div class="field"><label class="f" for="model">Claude model ID</label>
          <input type="text" id="model" list="models" value="${esc(s.claude_model)}" spellcheck="false" autocomplete="off">
          <datalist id="models">${data.model_suggestions.map((m) => `<option value="${esc(m)}">`).join("")}</datalist>
          <div class="hint">Change this when you want another Claude model. It applies to the next video.</div></div>
        <div class="field"><label class="f" for="deffort">Default effort</label><select id="deffort">${effortOpts(s.default_effort)}</select></div>
        <div class="field"><label class="f" for="cli">Claude Code program (optional)</label>
          <input type="text" id="cli" value="${esc(s.claude_cli)}" placeholder="${esc(data.claude_cli_found || "Not found: install Claude Code, or paste its path")}" spellcheck="false">
          <div class="hint">Leave empty to find it automatically.</div></div>
        <label class="toggle field"><input type="checkbox" id="plan" ${s.plan_with_claude ? "checked" : ""}> Let Claude plan the scenes for quick previews</label>
        <div class="row-btns"><button class="btn btn-dark btn-sm" id="savec">Save</button><button class="btn btn-ghost btn-sm" id="test">Test connection</button></div>
        <div class="alert" id="cmsg" hidden></div>
      </div>
      <div>
        <div class="panel">
          <div class="panel-title">Claude Studio engine<span class="state right ${S.engine.ready ? "rendered" : "failed"}">${S.engine.ready ? "Ready" : "Not ready"}</span></div>
          <p class="hint" style="margin:0 0 12px">Claude Studio renders Claude's animation with headless Chrome or Edge, using the toonshorts kit.</p>
          <div id="checks"></div>
          <div class="row-btns" id="installrow"></div>
          <div class="alert" id="emsg" hidden></div>
        </div>
        <div class="panel">
          <div class="panel-title">Defaults and Google Drive</div>
          <div class="field"><label class="f" for="dfolder">Google Drive folder on this computer</label>
            <input type="text" id="dfolder" value="${esc(s.drive_folder)}" placeholder="Install Google Drive for desktop, then paste the folder's path" spellcheck="false">
            <div class="hint">Nothing is saved there until you press Save to Google Drive on a video.</div></div>
          <div class="field"><label class="f" for="dlink">Google Drive folder link</label>
            <input type="text" id="dlink" value="${esc(s.drive_link)}" placeholder="https://drive.google.com/drive/folders/…" spellcheck="false">
            <div class="hint">A shortcut to open the folder online.</div></div>
          <div class="field"><label class="f" for="dstyle">Style</label><select id="dstyle">${styleOpts}</select></div>
          <div class="grid2"><div class="field"><label class="f" for="dvoice">Voice</label><select id="dvoice">${voiceOpts}</select></div>
            <div class="field"><label class="f" for="dengine">Engine</label><select id="dengine"><option value="quick">Quick preview</option><option value="studio">Claude Studio</option></select></div></div>
          <button class="btn btn-dark btn-sm" id="saved">Save</button>
        </div>
      </div>
    </div>`;
  let cmode = s.claude;
  const setC = (v) => { cmode = v; $$("#cmode button").forEach((b) => b.classList.toggle("on", b.dataset.v === v)); };
  $$("#cmode button").forEach((b) => b.addEventListener("click", () => setC(b.dataset.v)));
  setC(s.claude);
  $("#dstyle").value = s.default_style; $("#dvoice").value = s.default_voice; $("#dengine").value = s.default_engine;

  const drawStatus = () => {
    const st = S.settings.settings, found = S.settings.claude_cli_found;
    $("#cstatus").innerHTML = st.claude === "off" ? `<span class="dot"></span>Claude is off. Everything is planned and drawn offline.`
      : found ? `<span class="dot ok"></span>Claude Code found · model <b>${esc(st.claude_model)}</b>`
        : `<span class="dot bad"></span>Claude Code was not found on this computer.`;
  };
  const drawEngine = () => {
    const e = S.engine, ins = e.install || {};
    const row = (ok, label, detail) => `<div class="check"><span class="ic ${ok ? "ok" : ""}">${ok ? "✓" : "✕"}</span><span>${label}</span><code title="${esc(detail || "")}">${esc(detail || "")}</code></div>`;
    $("#checks").innerHTML = row(!!e.node && parseInt((e.node || "v0").slice(1)) >= 18, "Node.js 18 or newer", e.node || "missing")
      + row(!!e.browser, "Chrome or Edge", e.browser || "missing") + row(e.ffmpeg, "FFmpeg", e.ffmpeg ? "found" : "missing")
      + row(e.packages, "Animation packages (three.js, puppeteer-core)", e.packages ? "installed" : "not installed")
      + row(claudeOn(), "Claude connection", claudeOn() ? S.settings.settings.claude_model : "needed");
    $("#installrow").innerHTML = e.packages ? "" : `<button class="btn btn-lime btn-sm" id="install" ${ins.state === "running" ? "disabled" : ""}>${ins.state === "running" ? "Installing… (about 55 MB)" : "Install animation packages"}</button>`;
    const em = $("#emsg");
    em.hidden = !(ins.state === "failed" || ins.state === "done");
    em.className = `alert ${ins.state === "failed" ? "err" : "ok"}`;
    em.textContent = ins.state === "failed" ? ins.error : "Installed.";
    const b = $("#install");
    if (b) b.addEventListener("click", async () => {
      try { await api("/api/v1/engine/install", { method: "POST", body: {} }); S.engine = await api("/api/v1/engine"); drawEngine(); watch(); }
      catch (e2) { toast(errText(e2), "err"); }
    });
  };
  const watch = () => every(2000, async () => {
    if (token !== S.view) return;
    S.engine = await api("/api/v1/engine"); drawEngine();
    if (S.engine.install.state !== "running") { S.timers.forEach(clearInterval); S.timers = []; refreshStatus(); }
  });
  drawStatus(); drawEngine();
  if (S.engine.install && S.engine.install.state === "running") watch();

  const cmsg = (text, kind = "") => { const m = $("#cmsg"); m.hidden = !text; m.className = `alert ${kind}`; m.textContent = text; };
  const save = async (patch, btn) => {
    btn.disabled = true;
    try { await api("/api/v1/settings", { method: "PUT", body: patch }); await refreshStatus(); drawStatus(); drawEngine(); toast("Saved."); return true; }
    catch (e) { toast(errText(e), "err"); return false; }
    finally { btn.disabled = false; }
  };
  $("#savec").addEventListener("click", () => save({ claude: cmode, claude_model: $("#model").value.trim(), claude_cli: $("#cli").value.trim(), plan_with_claude: $("#plan").checked, default_effort: $("#deffort").value }, $("#savec")));
  $("#saved").addEventListener("click", () => save({ default_style: $("#dstyle").value, default_voice: $("#dvoice").value, default_engine: $("#dengine").value, drive_folder: $("#dfolder").value.trim(), drive_link: $("#dlink").value.trim() }, $("#saved")));
  $("#test").addEventListener("click", async () => {
    const b = $("#test"); b.disabled = true; cmsg(`Asking ${$("#model").value.trim()} for a one-word answer…`);
    try {
      const r = await api("/api/v1/settings/test-claude", { method: "POST", body: { model: $("#model").value.trim() } });
      cmsg(`Connected. ${r.model} answered in ${r.seconds} s through your Claude Code login.`, "ok");
    } catch (e) { cmsg(errText(e), "err"); }
    finally { b.disabled = false; }
  });
}

// ------------------------------------------------------------------ boot

async function boot() {
  $("#menu").addEventListener("click", () => $("#nav").classList.toggle("open"));
  try {
    [S.styles, S.voices] = await Promise.all([api("/api/v1/styles"), api("/api/v1/voices")]);
  } catch (e) { $("#view").innerHTML = `<div class="wrap"><div class="alert err">${esc(errText(e))}</div></div>`; return; }
  await refreshStatus();
  api("/api/v1/health").then((h) => { $("#footver").textContent = `${h.app} ${h.version}`; }).catch(() => {});
  window.addEventListener("hashchange", route);
  route();
}
boot();
