const app = document.querySelector("#app");
const navLinks = [...document.querySelectorAll(".nav-link")];
let recordings = [];
let selectedRecording = null;
let selectedTier = "clean";
let recording = false;
let captureBusy = false;
let startedAt = 0;
let timerInterval;

const icon = (name, label) => `<span class="icon icon-${name}" aria-hidden="true">${label}</span>`;

const setStatus = (text) => {
  const node = document.querySelector("#record-status");
  if (node) node.textContent = text;
};

async function invoke(command, args = {}) {
  const invokeCommand = window.__TAURI__?.core?.invoke || window.__TAURI_INTERNALS__?.invoke;
  if (!invokeCommand) return null;
  return invokeCommand("engine_command", { command, args });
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
  const stamp = new Date()
    .toLocaleDateString(undefined, { month: "short", day: "numeric" })
    .toUpperCase();

  app.innerHTML = `<section class="page recording-page">
    <div class="page-heading pane-static">
      <div>
        <p class="eyebrow">Capture</p>
        <h1>Make space<br>for <em>your thoughts.</em></h1>
      </div>
      <span class="date-stamp">${stamp}</span>
    </div>
    <div class="record-panel">
      <div class="pulse-ring ${recording ? "is-recording" : ""}">
        <button class="record-button" id="record-button" aria-label="${
          recording ? "Stop recording" : "Start recording"
        }" ${captureBusy ? "disabled" : ""}>${
          recording ? icon("stop", "■") : icon("record", "●")
        }</button>
      </div>
      <p class="record-status" id="record-status">${
        captureBusy
          ? "Connecting to local engine"
          : recording
            ? "Listening locally"
            : "Ready when you are"
      }</p>
      <p class="timer" id="timer">00:00</p>
      <div class="level-meter" aria-hidden="true">${"<i></i>".repeat(24)}</div>
    </div>
    <div class="capture-footer pane-static">
      <div><span class="label">Input</span><strong>Default microphone</strong></div>
      <div><span class="label">Processing</span><strong>CPU · int8</strong></div>
      <button class="text-button" data-page-link="settings">Configure ${icon("arrow", "→")}</button>
      <button class="upload-button" id="upload-button">${icon("upload", "↑")} Upload audio</button>
      <input id="audio-upload" type="file" accept="audio/wav,.wav" hidden>
    </div>
  </section>`;

  document
    .querySelector("#record-button")
    .addEventListener("click", toggleRecording);
  document
    .querySelector('[data-page-link="settings"]')
    .addEventListener("click", () => {
      location.hash = "settings";
    });
  document
    .querySelector("#upload-button")
    .addEventListener("click", () =>
      document.querySelector("#audio-upload").click(),
    );
  document
    .querySelector("#audio-upload")
    .addEventListener("change", importAudio);
}

async function toggleRecording() {
  if (captureBusy) return;
  recording = !recording;
  captureBusy = true;
  renderRecording();
  if (recording) {
    try {
      const result = await invoke("start_recording");
      if (result === null) {
        recording = false;
        captureBusy = false;
        renderRecording();
        document.querySelector("#record-status").textContent = "Open Sylva with cargo run to record";
        return;
      }
      captureBusy = false;
      renderRecording();
      startedAt = Date.now();
      timerInterval = setInterval(() => {
        document.querySelector("#timer").textContent = formatDuration(
          (Date.now() - startedAt) / 1000,
        );
      }, 250);
    } catch (error) {
      recording = false;
      captureBusy = false;
      renderRecording();
      document.querySelector("#record-status").textContent = error.message || "Microphone unavailable";
    }
    return;
  }
  clearInterval(timerInterval);
  let stopped;
  try {
    document.querySelector("#record-status").textContent = "Saving recording";
    stopped = await invoke("stop_recording");
    if (stopped?.id) {
      await loadRecordings();
      renderRecording();
      document.querySelector("#record-status").textContent = "Processing offline";
      try {
        await invoke("process", { recording_id: stopped.id });
      } catch (error) {
        console.error(error);
      }
    }
  } catch (error) {
    console.error(error);
  } finally {
    await loadRecordings();
    captureBusy = false;
  }
  renderRecording();
  if (stopped === undefined) {
    document.querySelector("#record-status").textContent = "Could not save recording";
  }
}

async function importAudio(event) {
  const file = event.target.files[0];
  if (!file) return;
  const status = document.querySelector("#record-status");
  status.textContent = `Importing ${file.name}`;
  try {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let binary = "";
    bytes.forEach((byte) => { binary += String.fromCharCode(byte); });
    const result = await invoke("import_audio", { filename: file.name, data: btoa(binary) });
    if (!result?.id) throw new Error("The audio could not be imported");
    await loadRecordings();
    await invoke("process", { recording_id: result.id });
    await loadRecordings();
    location.hash = `history/${result.id}`;
  } catch (error) {
    status.textContent = error.message || "Import failed";
  } finally {
    event.target.value = "";
  }
}

function renderHistory() {
  const rows = recordings.length
    ? recordings
        .map(
          (item) =>
            `<button class="recording-row" data-recording="${item.id}"><span class="row-date">${new Date(
              item.created_at,
            )
              .toLocaleDateString(undefined, { month: "short", day: "numeric" })
              .toUpperCase()}</span><span class="row-preview">${
              item.preview || "No transcript yet"
            }</span><span class="row-duration">${formatDuration(
              item.duration_seconds,
            )} <b>${item.status}</b></span></button>`,
        )
        .join("")
    : `<div class="empty-state"><span>◌</span><h2>No recordings yet</h2><p>Record a voice note and it will land here — stored on this device only.</p></div>`;

  app.innerHTML = `<section class="page">
    <div class="page-heading pane-static">
      <div><p class="eyebrow">Library</p><h1>History</h1></div>
      <span class="count">${recordings.length} recordings</span>
    </div>
    <div class="toolbar pane-static"><span class="label">All recordings</span><button class="filter-button">Newest first ${icon("chevron", "⌄")}</button></div>
    <div class="scroll-area">
      <div class="recording-list">${rows}</div>
    </div>
  </section>`;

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
  const current = recordings.find((item) => item.id === id);

  app.innerHTML = `<section class="page viewer-page">
    <button class="back-button pane-static" id="back">← History</button>
    <div class="viewer-heading pane-static">
      <div><p class="eyebrow">Transcript</p><h1>${new Date(
        current?.created_at || Date.now(),
      ).toLocaleDateString(undefined, {
        weekday: "long",
        month: "long",
        day: "numeric",
      })}</h1></div>
      <span class="status-chip">${current?.status || "done"}</span>
    </div>
    <div class="player pane-static">
      <button id="play" class="play-button" aria-label="Play recording">▶</button>
      <div class="player-track">
        <div class="track-line" id="track-line"><i></i></div>
        <div class="player-times"><span id="audio-elapsed">00:00</span><span id="audio-time">${formatDuration(
          current?.duration_seconds,
        )}</span></div>
      </div>
      <audio id="audio" preload="metadata"></audio>
    </div>
    <div class="tier-tabs pane-static">${["raw", "clean", "rephrased"]
      .map(
        (tier) =>
          `<button class="tier-tab ${
            selectedTier === tier ? "active" : ""
          }" data-tier="${tier}">${tier}</button>`,
      )
      .join("")}</div>
    <div class="scroll-area">
      <article class="transcript" id="transcript">${
        transcript.segments?.length
          ? transcript.segments
              .map(
                (segment, index) =>
                  `<span class="transcript-segment" data-start="${
                    segment.start_ms / 1000
                  }" data-end="${segment.end_ms / 1000}" data-index="${index}">${segment.text} </span>`,
              )
              .join("")
          : transcript.text
      }</article>
    </div>
  </section>`;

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
  const convertFileSrc = window.__TAURI__?.core?.convertFileSrc;
  if (current?.raw_audio_path && convertFileSrc) {
    audio.src = convertFileSrc(current.raw_audio_path);
  }

  const playButton = document.querySelector("#play");
  playButton.addEventListener("click", () =>
    audio.paused ? audio.play() : audio.pause(),
  );
  audio.addEventListener("play", () => {
    playButton.textContent = "❙❙";
  });
  audio.addEventListener("pause", () => {
    playButton.textContent = "▶";
  });

  const fill = document.querySelector(".track-line i");
  const elapsed = document.querySelector("#audio-elapsed");
  const scroller = document.querySelector(".viewer-page .scroll-area");

  audio.addEventListener("timeupdate", () => {
    const total = audio.duration || current?.duration_seconds || 0;
    if (total) fill.style.width = `${(audio.currentTime / total) * 100}%`;
    elapsed.textContent = formatDuration(audio.currentTime);

    let active = null;
    document.querySelectorAll(".transcript-segment").forEach((segment) => {
      const isCurrent =
        audio.currentTime >= segment.dataset.start &&
        audio.currentTime <= segment.dataset.end;
      segment.classList.toggle("current", isCurrent);
      if (isCurrent) active = segment;
    });

    if (active && scroller) {
      const box = active.getBoundingClientRect();
      const frame = scroller.getBoundingClientRect();
      if (box.top < frame.top || box.bottom > frame.bottom) {
        scroller.scrollTop += box.top - frame.top - frame.height / 3;
      }
    }
  });

  document.querySelectorAll(".transcript-segment").forEach((segment) =>
    segment.addEventListener("click", () => {
      audio.currentTime = Number(segment.dataset.start) || 0;
      if (audio.paused) audio.play().catch(() => {});
    }),
  );
}

function renderSearch() {
  app.innerHTML = `<section class="page">
    <div class="page-heading pane-static"><div><p class="eyebrow">Find a moment</p><h1>Search</h1></div></div>
    <label class="search-box pane-static"><span>⌕</span><input id="search-input" type="search" placeholder="Search your transcripts" autofocus></label>
    <div class="scroll-area">
      <div id="search-results" class="search-results"><div class="empty-state compact"><span>⌕</span><p>Search across your local transcripts.</p></div></div>
    </div>
  </section>`;

  document.querySelector("#search-input").addEventListener("input", (event) => {
    const term = event.target.value.toLowerCase();
    const results = recordings.filter((item) =>
      item.preview?.toLowerCase().includes(term),
    );
    document.querySelector("#search-results").innerHTML =
      results
        .map(
          (item) =>
            `<button class="search-result" data-recording="${item.id}"><strong>${item.preview}</strong><small>${new Date(
              item.created_at,
            )
              .toLocaleDateString()
              .toUpperCase()}</small></button>`,
        )
        .join("") ||
      '<div class="empty-state compact"><p>No matching transcripts.</p></div>';

    const scroller = document.querySelector(".scroll-area");
    if (scroller) scroller.scrollTop = 0;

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
  app.innerHTML = `<section class="page">
    <div class="page-heading pane-static"><div><p class="eyebrow">Your rhythm</p><h1>Statistics</h1></div></div>
    <div class="scroll-area">
      <div class="stat-grid">
        <div class="stat-card accent"><span>Total recording time</span><strong>${formatDuration(total)}</strong><small>Across your local archive</small></div>
        <div class="stat-card"><span>Recordings</span><strong>${recordings.length}</strong><small>Voice notes captured</small></div>
        <div class="stat-card"><span>Processing</span><strong>CPU</strong><small>Private by default</small></div>
      </div>
      <div class="chart-panel">
        <div class="panel-heading"><h2>Activity</h2><span>Last 7 days</span></div>
        <div class="bars">${[28, 46, 35, 62, 42, 76, recordings.length ? 88 : 20]
          .map(
            (height, index) =>
              `<div><i style="height:${height}%"></i><small>${["M", "T", "W", "T", "F", "S", "S"][index]}</small></div>`,
          )
          .join("")}</div>
      </div>
    </div>
  </section>`;
}

function renderSettings() {
  app.innerHTML = `<section class="page settings-page">
    <div class="page-heading pane-static"><div><p class="eyebrow">Workspace</p><h1>Settings</h1></div></div>
    <div class="settings-list">
      <label class="setting-row"><span><strong>ASR model</strong><small>CPU-first transcription model</small></span><select><option>Small · int8</option><option>Medium · int8</option><option>Large · int8</option></select></label>
      <label class="setting-row"><span><strong>Language detection</strong><small>Allow Hindi, English, and Hinglish switching</small></span><input type="checkbox" checked></label>
      <label class="setting-row"><span><strong>Filler detection</strong><small>Annotate common speech fillers</small></span><input type="checkbox" checked></label>
      <label class="setting-row"><span><strong>Keep raw audio</strong><small>Preserve original recordings for reprocessing</small></span><input type="checkbox" checked></label>
    </div>
    <div class="settings-note pane-static"><span>◌</span><p>Your recordings and transcripts stay on this device. No account or network connection is required.</p></div>
  </section>`;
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

window.addEventListener("keydown", (event) => {
  const typing = ["INPUT", "SELECT", "TEXTAREA"].includes(
    document.activeElement?.tagName,
  );
  if (event.code === "Space" && !typing && pageName() === "recording") {
    event.preventDefault();
    toggleRecording();
  }
});

window.addEventListener("hashchange", render);
render();
