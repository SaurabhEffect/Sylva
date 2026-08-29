const app = document.querySelector("#app");
const navLinks = [...document.querySelectorAll(".nav-link")];
let recordings = [];
let selectedRecording = null;
let selectedTier = "clean";
let recording = false;
let startedAt = 0;
let timerInterval;

async function invoke(command, args = {}) {
  if (!window.__TAURI__?.core?.invoke) return null;
  return window.__TAURI__.core.invoke("engine_command", { command, args });
}

function formatDuration(seconds = 0) {
  const minutes = Math.floor(seconds / 60);
  return `${String(minutes).padStart(2, "0")}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
}

function pageName() {
  return location.hash.slice(1).split("/")[0] || "recording";
}

function setActive(page) {
  navLinks.forEach((link) =>
    link.classList.toggle("active", link.dataset.page === page),
  );
}

async function loadRecordings() {
  const result = await invoke("list_recordings");
  recordings = result || recordings;
}

function renderRecording() {
  app.innerHTML = `<section class="page recording-page">
    <div class="page-heading"><div><p class="eyebrow">CAPTURE</p><h1>Make space for<br><em>your thoughts.</em></h1></div><span class="date-stamp">${new Date().toLocaleDateString(undefined, { month: "short", day: "numeric" })}</span></div>
    <div class="record-panel"><div class="pulse-ring ${recording ? "is-recording" : ""}"><button class="record-button" id="record-button" aria-label="${recording ? "Stop recording" : "Start recording"}">${recording ? "■" : "●"}</button></div><p class="record-status" id="record-status">${recording ? "Listening locally" : "Ready when you are"}</p><p class="timer" id="timer">00:00</p><div class="level-meter"><i></i><i></i><i></i><i></i><i></i><i></i><i></i><i></i><i></i><i></i><i></i><i></i></div></div>
    <div class="capture-footer"><div><span class="label">INPUT</span><strong>Default microphone</strong></div><div><span class="label">PROCESSING</span><strong>CPU · int8</strong></div><button class="text-button" data-page-link="settings">Configure <span>→</span></button></div>
  </section>`;
  document
    .querySelector("#record-button")
    .addEventListener("click", toggleRecording);
  document
    .querySelector('[data-page-link="settings"]')
    .addEventListener("click", () => {
      location.hash = "settings";
    });
}

async function toggleRecording() {
  recording = !recording;
  renderRecording();
  if (recording) {
    const result = await invoke("start_recording");
    if (result === null)
      document.querySelector("#record-status").textContent =
        "Preview mode · local capture";
    startedAt = Date.now();
    timerInterval = setInterval(() => {
      document.querySelector("#timer").textContent = formatDuration(
        (Date.now() - startedAt) / 1000,
      );
    }, 250);
    return;
  }
  clearInterval(timerInterval);
  const stopped = await invoke("stop_recording");
  if (stopped?.id) {
    document.querySelector("#record-status").textContent = "Processing offline";
    await invoke("process", { recording_id: stopped.id });
    await loadRecordings();
  }
  renderRecording();
}

function renderHistory() {
  const rows = recordings.length
    ? recordings
        .map(
          (item) =>
            `<button class="recording-row" data-recording="${item.id}"><span class="row-date">${new Date(item.created_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</span><span class="row-preview">${item.preview || "No transcript yet"}</span><span class="row-duration">${formatDuration(item.duration_seconds)} <b>${item.status}</b></span></button>`,
        )
        .join("")
    : '<div class="empty-state"><span>◌</span><h2>No recordings yet</h2><p>Your local voice notes will appear here.</p></div>';
  app.innerHTML = `<section class="page"><div class="page-heading"><div><p class="eyebrow">LIBRARY</p><h1>History</h1></div><span class="count">${recordings.length} recordings</span></div><div class="toolbar"><span class="label">ALL RECORDINGS</span><button class="filter-button">Newest first ▾</button></div><div class="recording-list">${rows}</div></section>`;
  document.querySelectorAll("[data-recording]").forEach((row) =>
    row.addEventListener("click", () => {
      selectedRecording = row.dataset.recording;
      location.hash = `history/${selectedRecording}`;
    }),
  );
}

async function renderViewer(id) {
  const data = await invoke("get_transcripts", { recording_id: id });
  const fallback = {
    text: "Transcript unavailable in preview mode.",
    segments: [],
  };
  const transcript =
    data?.[selectedTier] || data?.clean || data?.raw || fallback;
  app.innerHTML = `<section class="page viewer-page"><button class="back-button" id="back">← History</button><div class="viewer-heading"><div><p class="eyebrow">TRANSCRIPT</p><h1>${new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" })}</h1></div><span class="status-chip">${recordings.find((item) => item.id === id)?.status || "done"}</span></div><div class="player"><button id="play" class="play-button">▶</button><div class="player-track"><div class="track-line"><i></i></div><div class="player-times"><span>00:00</span><span id="audio-time">${formatDuration(recordings.find((item) => item.id === id)?.duration_seconds)}</span></div></div><audio id="audio" preload="metadata"></audio></div><div class="tier-tabs">${["raw", "clean", "rephrased"].map((tier) => `<button class="tier-tab ${selectedTier === tier ? "active" : ""}" data-tier="${tier}">${tier}</button>`).join("")}</div><article class="transcript" id="transcript">${transcript.segments?.length ? transcript.segments.map((segment, index) => `<span class="transcript-segment" data-start="${segment.start_ms / 1000}" data-end="${segment.end_ms / 1000}" data-index="${index}">${segment.text} </span>`).join("") : transcript.text}</article></section>`;
  document.querySelector("#back").addEventListener("click", () => {
    location.hash = "history";
  });
  document.querySelectorAll("[data-tier]").forEach((tab) =>
    tab.addEventListener("click", () => {
      selectedTier = tab.dataset.tier;
      renderViewer(id);
    }),
  );
  const audio = document.querySelector("#audio");
  const recording = recordings.find((item) => item.id === id);
  const convertFileSrc = window.__TAURI__?.core?.convertFileSrc;
  if (recording?.raw_audio_path && convertFileSrc) {
    audio.src = convertFileSrc(recording.raw_audio_path);
  }
  document
    .querySelector("#play")
    .addEventListener("click", () =>
      audio.paused ? audio.play() : audio.pause(),
    );
  audio.addEventListener("timeupdate", () => {
    document
      .querySelectorAll(".transcript-segment")
      .forEach((segment) =>
        segment.classList.toggle(
          "current",
          audio.currentTime >= segment.dataset.start &&
            audio.currentTime <= segment.dataset.end,
        ),
      );
  });
}

function renderSearch() {
  app.innerHTML = `<section class="page"><div class="page-heading"><div><p class="eyebrow">FIND A MOMENT</p><h1>Search</h1></div></div><label class="search-box"><span>⌕</span><input id="search-input" type="search" placeholder="Search your transcripts" autofocus></label><div id="search-results" class="search-results"><div class="empty-state compact"><span>⌕</span><p>Search across your local transcripts.</p></div></div></section>`;
  document.querySelector("#search-input").addEventListener("input", (event) => {
    const term = event.target.value.toLowerCase();
    const results = recordings.filter((item) =>
      item.preview?.toLowerCase().includes(term),
    );
    document.querySelector("#search-results").innerHTML =
      results
        .map(
          (item) =>
            `<button class="search-result" data-recording="${item.id}"><strong>${item.preview}</strong><small>${new Date(item.created_at).toLocaleDateString()}</small></button>`,
        )
        .join("") ||
      '<div class="empty-state compact"><p>No matching transcripts.</p></div>';
    document.querySelectorAll(".search-result").forEach((row) =>
      row.addEventListener("click", () => {
        selectedRecording = row.dataset.recording;
        location.hash = `history/${selectedRecording}`;
      }),
    );
  });
}

function renderStatistics() {
  const total = recordings.reduce(
    (sum, item) => sum + (item.duration_seconds || 0),
    0,
  );
  app.innerHTML = `<section class="page"><div class="page-heading"><div><p class="eyebrow">YOUR RHYTHM</p><h1>Statistics</h1></div></div><div class="stat-grid"><div class="stat-card accent"><span>Total recording time</span><strong>${formatDuration(total)}</strong><small>Across your local archive</small></div><div class="stat-card"><span>Recordings</span><strong>${recordings.length}</strong><small>Voice notes captured</small></div><div class="stat-card"><span>Processing</span><strong>CPU</strong><small>Private by default</small></div></div><div class="chart-panel"><div class="panel-heading"><h2>Activity</h2><span>Last 7 days</span></div><div class="bars">${[28, 46, 35, 62, 42, 76, recordings.length ? 88 : 20].map((height, index) => `<div><i style="height:${height}%"></i><small>${["M", "T", "W", "T", "F", "S", "S"][index]}</small></div>`).join("")}</div></div></section>`;
}

function renderSettings() {
  app.innerHTML = `<section class="page"><div class="page-heading"><div><p class="eyebrow">WORKSPACE</p><h1>Settings</h1></div></div><div class="settings-list"><label class="setting-row"><span><strong>ASR model</strong><small>CPU-first transcription model</small></span><select><option>Small · int8</option><option>Medium · int8</option><option>Large · int8</option></select></label><label class="setting-row"><span><strong>Language detection</strong><small>Allow Hindi, English, and Hinglish switching</small></span><input type="checkbox" checked></label><label class="setting-row"><span><strong>Filler detection</strong><small>Annotate common speech fillers</small></span><input type="checkbox" checked></label><label class="setting-row"><span><strong>Keep raw audio</strong><small>Preserve original recordings for reprocessing</small></span><input type="checkbox" checked></label></div><div class="settings-note"><span>◌</span><p>Your recordings and transcripts stay on this device. No account or network connection is required.</p></div></section>`;
}

async function render() {
  const page = pageName();
  setActive(page);
  await loadRecordings();
  if (page === "history" && location.hash.split("/")[1])
    return renderViewer(location.hash.split("/")[1]);
  if (page === "history") return renderHistory();
  if (page === "search") return renderSearch();
  if (page === "statistics") return renderStatistics();
  if (page === "settings") return renderSettings();
  renderRecording();
}

window.addEventListener("hashchange", render);
render();
