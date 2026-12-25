// Record from the microphone or import audio files.

import { engine, messageOf, normalizeError } from "../api.js";
import { jobPanel, watchJob } from "../jobs.js";
import { missingModelFrom, modelCard } from "../models.js";
import { button, confirmDialog, fill, h, icon, loading, notice, progressBar, setProgress, toast } from "../ui.js";
import { formatBytes, formatDate, formatDuration, formatSpan, formatTime, hashFor } from "../util.js";

const CHUNK_BYTES = 1024 * 1024;
const POLL_MS = 250;
const LEVEL_SAMPLES = 120;

export async function mount(root, ctx) {
  const view = {
    state: "idle",
    recordingId: null,
    level: 0,
    poll: null,
    polling: false,
    watchers: new Set(),
    importAbort: null,
    info: null,
    devices: [],
  };

  const notices = h("div", { class: "notices" });
  const recordButton = h("button", { class: "record-button", type: "button", disabled: true, "aria-keyshortcuts": "Space", onClick: toggle });
  const timer = h("p", { class: "timer" }, "0:00");
  const status = h("p", { class: "recorder-status", role: "status" });
  const meterFill = h("div", { class: "meter-fill" });
  const meter = h("div", { class: "meter", "aria-hidden": "true" }, meterFill);
  const trace = h("div", { class: "level-trace", "aria-hidden": "true" });
  trace.style.setProperty("--samples", LEVEL_SAMPLES);
  const deviceSelect = h("select", { name: "microphone", "aria-label": "Microphone" });
  const deviceField = h("div", { class: "device-field" }, icon("mic", 17), deviceSelect, meter);
  const discardButton = button("Discard", { variant: "quiet", icon: "trash", onClick: discard, hidden: true });
  const dropZone = h("section", { class: "dropzone", "aria-label": "Import audio" });
  const latest = h("div", { class: "stack" });
  const recent = h("section", { class: "recent", "aria-label": "Recent recordings" });
  const firstRun = h("p", { class: "help first-run", hidden: true },
    "Sylva will ask before downloading your first speech model. After that, you can transcribe offline.");
  const recorder = h(
    "section",
    { class: "recorder", "aria-label": "Recorder" },
    status,
    timer,
    trace,
    h("div", { class: "record-actions" }, recordButton, discardButton),
  );

  fill(root, loading("Opening recorder…"));
  const [info, devices, current, settings] = await Promise.all([
    engine("get_info").catch(() => null),
    engine("list_input_devices").catch(() => []),
    engine("recording_status").catch(() => ({ active: false })),
    engine("get_settings").catch(() => null),
  ]);
  if (!ctx.alive()) return undefined;
  view.info = info;
  view.devices = Array.isArray(devices) ? devices : [];
  buildNotices();
  buildDeviceList(settings?.settings?.input_device, current?.device);
  buildDropZone();
  loadRecent();

  if (current?.active) {
    view.state = "recording";
    view.recordingId = current.id;
    applyStatus(current);
    startPolling();
  }
  render();
  fill(
    root,
    h("header", { class: "page-head with-action" }, h("h1", {}, "Record"), deviceField),
    notices,
    recorder,
    dropZone,
    latest,
    firstRun,
    recent,
  );

  function canRecord() {
    return Boolean(view.info?.capabilities?.recording) && view.devices.length > 0;
  }

  async function loadRecent() {
    const page = await engine("list_recordings", { limit: 3 }).catch(() => null);
    if (!ctx.alive() || !page?.items?.length) return;
    fill(
      recent,
      h("div", { class: "card-head" }, h("h2", {}, "Recent recordings"),
        h("a", { href: "#/history" }, "View all", icon("forward", 15))),
      page.items.map((item) =>
        h("a", { class: "recent-row", href: hashFor("recording", item.id) },
          icon(item.source === "microphone" ? "mic" : "waveform"),
          h("strong", {}, item.original_name || (item.source === "microphone" ? "Recording" : "Imported audio")),
          h("span", { class: "recent-date" }, formatDate(item.created_at, { day: "numeric", month: "short" }), " · ", formatTime(item.created_at)),
          h("span", { class: "duration" }, formatDuration(item.duration_seconds))),
      ),
    );
  }

  function render() {
    const { state } = view;
    const busy = state === "starting" || state === "saving";
    const active = state === "recording";
    const label = state === "saving" ? "Saving…" : state === "starting" ? "Starting…" : active ? "Stop recording" : "Start recording";
    recorder.dataset.state = state;
    recordButton.disabled = busy || (state === "idle" && (!canRecord() || Boolean(view.importAbort)));
    recordButton.setAttribute("aria-label", label);
    recordButton.replaceChildren(
      active ? icon("stop", 19) : h("span", { class: "record-dot", "aria-hidden": "true" }),
      label, h("kbd", { "aria-hidden": "true" }, "Space"),
    );
    deviceSelect.disabled = state !== "idle" || !canRecord();
    discardButton.hidden = !active;
    meter.hidden = !active;
    firstRun.hidden = !view.info?.first_run || !view.info?.capabilities?.transcription || state !== "idle" || latest.hasChildNodes();
    if (state === "idle") {
      timer.textContent = "0:00";
      view.level = 0;
      trace.replaceChildren();
      meterFill.style.transform = "scaleX(1)";
      if (!status.dataset.keep) status.textContent = canRecord() ? "Ready to record" : "Microphone unavailable";
    }
    if (state === "starting") status.textContent = "Starting the microphone…";
    if (state === "saving") status.textContent = "Saving your recording…";
  }

  function setStatus(text, kind = "") {
    if (status.textContent === text && status.className === `recorder-status ${kind}`) return;
    status.textContent = text;
    status.dataset.keep = text ? "1" : "";
    status.className = `recorder-status ${kind}`;
  }

  function setLevel(level) {
    const peak = Math.min(1, Math.sqrt(Math.max(0, level)) * 1.15);
    view.level = Math.max(peak, view.level * 0.82);
    meterFill.style.transform = `scaleX(${(1 - view.level).toFixed(3)})`;
    // Keep only the last 30 seconds of peak levels. No raw audio enters the window.
    const bar = trace.childElementCount < LEVEL_SAMPLES ? h("span") : trace.firstElementChild;
    bar.style.height = `${peak * 100}%`;
    trace.append(bar);
  }

  function buildNotices() {
    const items = [];
    const capabilities = view.info?.capabilities || {};
    for (const warning of view.info?.warnings || []) items.push(notice("warn", "Heads up", warning));
    if (view.info && !capabilities.transcription) {
      items.push(
        notice(
          "warn",
          "Transcription is not installed",
          `${capabilities.transcription_error || "faster-whisper is missing."} You can still record and import audio for later.`,
        ),
      );
    }
    if (view.info && !capabilities.recording) {
      items.push(notice("info", "Recording from a microphone is not available", "The audio library (sounddevice) is not installed. Importing audio files works."));
    } else if (view.info && view.devices.length === 0) {
      items.push(notice("info", "No microphone found", "Connect or enable a microphone, then reopen this page. Importing audio files works without one."));
    }
    fill(notices, ...items);
  }

  function buildDeviceList(preference, current) {
    const options = [h("option", { value: "" }, preference || "System default")];
    let selected = "";
    for (const device of view.devices) {
      options.push(h("option", { value: String(device.index) }, `${device.name}${device.default ? " (default)" : ""}`));
      if (!selected && device.name === current) selected = String(device.index);
    }
    deviceSelect.replaceChildren(...options);
    deviceSelect.value = selected;
  }

  async function toggle() {
    if (recordButton.disabled) return;
    if (view.state === "idle") await start();
    else if (view.state === "recording") await stop();
  }

  async function start() {
    view.state = "starting";
    setStatus("");
    render();
    try {
      const payload = deviceSelect.value === "" ? {} : { device: Number(deviceSelect.value) };
      const result = await engine("start_recording", payload);
      view.recordingId = result.id;
      view.state = "recording";
      view.level = 0;
      if (recent.hidden) {
        recent.hidden = false;
        loadRecent();
      }
      fill(latest);
      setStatus("Recording");
      if (!ctx.alive()) return;
      startPolling();
    } catch (error) {
      view.state = "idle";
      setStatus(messageOf(error), "error");
    }
    render();
  }

  async function stop() {
    view.state = "saving";
    stopPolling();
    setStatus("");
    render();
    try {
      const result = await engine("stop_recording", { process: true });
      view.state = "idle";
      view.recordingId = null;
      setStatus("Saved.", "ok");
      showResult(result, "Latest recording");
    } catch (error) {
      view.state = "idle";
      setStatus(messageOf(error), "error");
    }
    render();
  }

  async function discard() {
    const yes = await confirmDialog({
      title: "Discard this recording?",
      message: "The audio recorded so far will be deleted. This cannot be undone.",
      confirmLabel: "Discard",
      danger: true,
    });
    if (!yes || view.state !== "recording") return;
    stopPolling();
    try {
      await engine("cancel_recording");
      view.state = "idle";
      view.recordingId = null;
      setStatus("Recording discarded.");
    } catch (error) {
      toast(messageOf(error), "error");
      if (ctx.alive()) startPolling();
    }
    render();
  }

  function startPolling() {
    stopPolling();
    view.poll = setInterval(pollOnce, POLL_MS);
  }

  function stopPolling() {
    clearInterval(view.poll);
    view.poll = null;
  }

  async function pollOnce() {
    if (view.polling || view.state !== "recording") return;
    view.polling = true;
    try {
      const current = await engine("recording_status");
      if (view.state !== "recording") return;
      if (!current.active) {
        stopPolling();
        view.state = "idle";
        setStatus("The recording ended unexpectedly. Check History for what was saved.", "error");
        render();
        return;
      }
      applyStatus(current);
    } catch {
      // The banner already says the engine is unreachable; keep trying quietly.
    } finally {
      view.polling = false;
    }
  }

  function applyStatus(current) {
    timer.textContent = formatDuration(current.elapsed_seconds);
    setLevel(current.level || 0);
    if (current.error) {
      setStatus(`The microphone stopped: ${current.error.error || "unknown problem"}. What was recorded so far is kept; press Stop to save it.`, "error");
    } else if (current.dropped_blocks) {
      setStatus("The computer is very busy, so some audio was skipped. Close other programs if you can.", "warn");
    } else {
      setStatus("Recording");
    }
  }

  function stopWatchers() {
    for (const watcher of view.watchers) watcher.stop();
    view.watchers.clear();
  }

  function watch(jobId, update) {
    const watcher = watchJob(jobId, update);
    view.watchers.add(watcher);
    watcher.finished.finally(() => view.watchers.delete(watcher)).catch(() => {});
    return watcher;
  }

  function showResult(result, heading, { append = false } = {}) {
    if (!append) stopWatchers();
    recent.hidden = true;
    firstRun.hidden = true;
    const { recording, job, process_error: processError } = result;
    const parts = [h("h2", {}, heading)];
    const summary = h(
      "p",
      { class: "muted" },
      `${formatSpan(recording.duration_seconds)} · ${recording.original_name || (recording.source === "microphone" ? "Microphone" : "Imported audio")}`,
    );
    parts.push(summary);
    if (recording.warning) parts.push(notice("warn", "", recording.warning));
    const body = h("div", { class: "stack" });
    parts.push(body);
    const card = h("section", { class: "card" }, parts);
    if (append) latest.append(card);
    else fill(latest, card);

    const openLink = (primary = true) => h("a", { class: primary ? "btn btn-primary" : "btn", href: hashFor("recording", recording.id) }, "Open transcript");
    const link = openLink();

    if (job) {
      const panel = jobPanel(job, { onCancel: (current) => engine("cancel_job", { job_id: current.id }).catch((error) => toast(messageOf(error), "error")) });
      fill(body, panel.node);
      watch(job.id, panel.update)
        .finished.then(async (final) => {
          if (!final || !ctx.alive()) return;
          if (final.status === "done") {
            const detail = await engine("get_recording", { recording_id: recording.id }).catch(() => null);
            fill(body, notice("ok", "Transcribed", detail?.preview ? h("p", { class: "preview" }, detail.preview) : null, [link]));
          } else if (final.status === "failed") {
            fill(body, notice("error", "Transcription failed", final.error || "Unknown problem."), h("div", { class: "row" }, retryButton(recording), link));
          } else {
            fill(body, notice("info", "Stopped", "The recording is saved. You can transcribe it from History."), h("div", { class: "row" }, link));
          }
        })
        .catch((error) => {
          if (ctx.alive()) fill(body, notice("warn", "Lost track of the transcription", `${messageOf(error)} The recording is saved; check History.`), h("div", { class: "row" }, link));
        });
    } else if (processError) {
      const missing = missingModelFrom(processError);
      if (missing) {
        fill(
          body,
          notice("info", "Saved. Transcription needs a model first", "Your recording is safe. Download the model below and it will be transcribed."),
          modelCard({
            model: missing.model,
            sizeMb: missing.sizeMb,
            recordingId: recording.id,
            onDone: ({ job: next }) => {
              if (next) showResult({ recording, job: next }, heading, { append });
            },
          }),
          h("div", { class: "row" }, openLink(false)),
        );
      } else {
        fill(body, notice("warn", "Saved, but not transcribed", processError.error || "Transcription could not be started."), h("div", { class: "row" }, retryButton(recording), link));
      }
    } else {
      fill(body, h("div", { class: "row" }, link));
    }
  }

  function retryButton(recording) {
    return button("Try again", {
      icon: "refresh",
      onClick: async () => {
        try {
          const { job } = await engine("process", { recording_id: recording.id });
          showResult({ recording, job }, "Latest recording");
        } catch (error) {
          const missing = missingModelFrom(error);
          if (missing) showResult({ recording, job: null, process_error: { error_code: error.code, error: error.message, details: error.details } }, "Latest recording");
          else toast(messageOf(error), "error");
        }
      },
    });
  }

  function buildDropZone() {
    const decode = Boolean(view.info?.capabilities?.audio_decode);
    const accept = decode ? ".wav,.mp3,.m4a,.aac,.ogg,.oga,.opus,.flac,.webm,.mp4,.wma,.aiff,.aif" : ".wav,audio/wav,audio/x-wav";
    const input = h("input", {
      type: "file",
      accept,
      multiple: true,
      class: "offscreen",
      id: "audio-file",
      name: "audio",
      tabindex: "-1",
      "aria-label": "Audio files",
      onChange: (event) => {
        importFiles([...event.target.files]);
        event.target.value = "";
      },
    });
    const choose = button("Choose audio files", { onClick: () => input.click() });
    const progress = progressBar(0, "Import progress");
    progress.hidden = true;
    const text = h("div", {}, h("strong", {}, "Drop audio files here"),
      h("p", { class: "help" }, decode ? "WAV, MP3, M4A, FLAC, MP4 and more" : "WAV only. Install PyAV for MP3, M4A and other formats."));
    const stateLine = h("p", { class: "muted", role: "status" });
    const abort = button("Cancel import", { variant: "quiet", hidden: true });
    fill(
      dropZone,
      icon("upload", 22),
      text,
      h("div", { class: "row end" }, choose, abort),
      progress,
      stateLine,
      input,
    );

    const setBusy = (busy) => {
      choose.hidden = busy;
      abort.hidden = !busy;
      progress.hidden = !busy;
      dropZone.classList.toggle("busy", busy);
    };

    dropZone.addEventListener("dragover", (event) => {
      event.preventDefault();
      dropZone.classList.add("over");
    });
    dropZone.addEventListener("dragleave", () => dropZone.classList.remove("over"));
    dropZone.addEventListener("drop", (event) => {
      event.preventDefault();
      dropZone.classList.remove("over");
      const files = [...(event.dataTransfer?.files || [])];
      if (files.length) importFiles(files);
    });

    view.importUi = { setBusy, progress, stateLine, abort };
  }

  async function importFiles(files) {
    const ui = view.importUi;
    if (!files.length || view.importAbort) return;
    if (view.state !== "idle") {
      toast("Stop the recording before importing a file.", "info");
      return;
    }
    const controller = { aborted: false };
    view.importAbort = controller;
    ui.abort.onclick = () => {
      controller.aborted = true;
    };
    ui.setBusy(true);
    render();
    try {
      for (const [index, file] of files.entries()) {
        if (controller.aborted) break;
        const prefix = files.length > 1 ? `File ${index + 1} of ${files.length}: ` : "";
        const result = await importOne(file, controller, (text, value) => {
          ui.stateLine.textContent = `${prefix}${text}`;
          setProgress(ui.progress, value);
        });
        if (result) showResult(result, files.length > 1 ? `Imported: ${file.name}` : "Imported recording", { append: files.length > 1 && index > 0 });
      }
      ui.stateLine.textContent = controller.aborted ? "Import cancelled." : "";
    } catch (error) {
      ui.stateLine.textContent = messageOf(error);
      toast(messageOf(error), "error");
    } finally {
      view.importAbort = null;
      ui.setBusy(false);
      render();
    }
  }

  async function importOne(file, controller, report) {
    if (!file.size) throw new Error(`“${file.name}” is empty.`);
    report(`Preparing ${file.name} (${formatBytes(file.size)})…`, 0);
    const { upload_id: uploadId } = await engine("import_audio_begin", { filename: file.name, size: file.size });
    try {
      let sent = 0;
      while (sent < file.size) {
        if (controller.aborted) {
          await engine("import_audio_abort", { upload_id: uploadId }).catch(() => {});
          return null;
        }
        const piece = file.slice(sent, sent + CHUNK_BYTES);
        await engine("import_audio_chunk", { upload_id: uploadId, data: await toBase64(piece) });
        sent += piece.size;
        report(`Importing ${file.name}: ${formatBytes(sent)} of ${formatBytes(file.size)}`, sent / file.size);
      }
      report(`Finishing ${file.name} (checking and converting the audio)…`, null);
      return await engine("import_audio_finish", { upload_id: uploadId, process: true });
    } catch (error) {
      await engine("import_audio_abort", { upload_id: uploadId }).catch(() => {});
      throw normalizeError(error);
    }
  }

  function onKey(event) {
    if (event.code !== "Space" || event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
    const target = event.target;
    if (!(target instanceof Element) || target.closest("button, a, input, select, textarea, summary, dialog, [contenteditable]")) return;
    event.preventDefault();
    toggle();
  }
  window.addEventListener("keydown", onKey);

  return () => {
    window.removeEventListener("keydown", onKey);
    stopPolling();
    stopWatchers();
    if (view.importAbort) view.importAbort.aborted = true;
  };
}

function toBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("The file could not be read."));
    reader.onload = () => {
      const text = String(reader.result);
      resolve(text.slice(text.indexOf(",") + 1));
    };
    reader.readAsDataURL(blob);
  });
}
