// Recording playback, transcript tiers, annotations, tags, and actions.

import { audioUrl, engine, messageOf } from "../api.js";
import { jobPanel, watchJob } from "../jobs.js";
import { missingModelFrom, modelCard } from "../models.js";
import { button, confirmDialog, emptyState, fill, h, icon, notice, toast } from "../ui.js";
import { copyText, formatDateTime, formatDuration, formatSpan, hashFor, languageName } from "../util.js";

const TIERS = [
  { id: "raw", label: "Raw", about: "Exactly what the speech model heard, including “um”, repeats and false starts." },
  { id: "clean", label: "Clean", about: "Filler words taken out. Everything else is exactly as the speech model heard it." },
  { id: "rephrased", label: "Rephrased", about: "Tidied into readable sentences and paragraphs." },
];

const PATTERN_LABELS = { repetition: "Repeated word", stutter: "Stutter", pause: "Long pause" };

export async function mount(root, ctx) {
  const id = ctx.parts[0];
  if (!id) {
    ctx.navigate("#/history");
    return undefined;
  }

  let data;
  try {
    data = await engine("get_transcripts", { recording_id: id });
  } catch (error) {
    if (!ctx.alive()) return undefined;
    fill(
      root,
      h("header", { class: "page-head" }, h("h1", {}, "Recording")),
      error.code === "NOT_FOUND"
        ? emptyState("This recording no longer exists", "It may have been deleted.", h("a", { class: "btn btn-primary", href: "#/history" }, "Back to History"))
        : notice("error", "The recording could not be opened", messageOf(error), [button("Try again", { icon: "refresh", onClick: ctx.rerender })]),
    );
    return undefined;
  }
  if (!ctx.alive()) return undefined;

  const view = {
    recording: data.recording,
    transcripts: data.transcripts || {},
    tier: null,
    fillers: true,
    stammers: true,
    follow: true,
    current: -1,
    starts: [],
    rows: [],
    watcher: null,
    tagNames: [],
  };
  const available = TIERS.filter((tier) => view.transcripts[tier.id]);
  view.tier = available.some((tier) => tier.id === ctx.query.tier) ? ctx.query.tier : (available.find((tier) => tier.id === "clean") || available[0])?.id || null;

  const recording = () => view.recording;
  const audio = h("audio", { controls: true, preload: "metadata", class: "audio", "aria-label": "Recording playback" });
  const audioNote = h("p", { class: "help", role: "status" });
  const speed = h(
    "select",
    { name: "speed", "aria-label": "Playback speed", onChange: () => (audio.playbackRate = Number(speed.value)) },
    ...[0.75, 1, 1.25, 1.5, 2].map((rate) => h("option", { value: String(rate), selected: rate === 1 }, `${rate}×`)),
  );
  const jobArea = h("div", { class: "stack" });
  const tabs = h("div", { class: "tabs", role: "tablist", "aria-label": "Transcript version" });
  const tools = h("div", { class: "transcript-tools" });
  const aboutLine = h("p", { class: "help" });
  const body = h("div", { class: "transcript", id: "transcript", role: "tabpanel", tabindex: "0" });
  const tagArea = h("section", { class: "tags", "aria-labelledby": "tags-heading" });
  const header = h("header", { class: "page-head" });
  const copy = button("Copy text", {
    icon: "copy",
    variant: "quiet",
    hidden: !available.length,
    onClick: async () => toast((await copyText(view.transcripts[view.tier]?.text || "")) ? "Copied." : "Could not copy. Select the text and copy it instead.", "info"),
  });

  fill(
    root,
    h("a", { class: "back", href: "#/history" }, icon("back", 16), "History"),
    header,
    h("section", { class: "player", "aria-label": "Audio" }, h("div", { class: "row" }, audio, speed), audioNote),
    jobArea,
    h("section", { "aria-label": "Transcript" },
      h("div", { class: "tab-bar", hidden: !available.length }, tabs, copy),
      aboutLine, tools, body),
    tagArea,
    h(
      "section",
      { class: "row recording-actions", "aria-label": "Actions" },
      button("Transcribe again", { icon: "refresh", onClick: () => transcribe(true) }),
      button("Delete recording", { variant: "danger", icon: "trash", onClick: remove }),
    ),
  );

  drawHeader();
  setupAudio();
  drawTabs();
  drawTools();
  drawBody();
  drawTags();
  drawJobArea();
  loadTagNames();

  function drawHeader() {
    const rec = recording();
    const bits = [formatDateTime(rec.created_at), formatSpan(rec.duration_seconds)];
    const language = languageName(view.transcripts[view.tier]?.language_detected || rec.language);
    if (language) bits.push(language);
    fill(
      header,
      h("h1", {}, rec.original_name || (rec.source === "microphone" ? "Recording" : "Imported audio")),
      h("p", { class: "lede" }, bits.filter(Boolean).join(" · ")),
    );
  }

  function setupAudio() {
    const rec = recording();
    const path = rec.audio_path;
    if (!path || !rec.has_audio) {
      audio.hidden = true;
      speed.hidden = true;
      audioNote.textContent = "The audio file is not available, so playback is turned off. The transcript is unaffected.";
      return;
    }
    audio.src = audioUrl(path);
    audio.addEventListener("error", () => {
      audioNote.textContent =
        rec.audio_kind === "raw"
          ? "This audio format cannot be played inside Sylva. The transcript is unaffected."
          : "The audio could not be played.";
    });
    audio.addEventListener("timeupdate", onTime);
    audio.addEventListener("seeked", onTime);
  }

  function onTime() {
    if (!view.starts.length) return;
    const now = audio.currentTime * 1000;
    let low = 0;
    let high = view.starts.length - 1;
    let found = -1;
    while (low <= high) {
      const middle = (low + high) >> 1;
      if (view.starts[middle] <= now + 80) {
        found = middle;
        low = middle + 1;
      } else {
        high = middle - 1;
      }
    }
    if (found === view.current) return;
    view.rows[view.current]?.classList.remove("current");
    view.current = found;
    const row = view.rows[found];
    if (!row) return;
    row.classList.add("current");
    if (view.follow && !audio.paused) {
      const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      row.scrollIntoView({ block: "center", behavior: reduce ? "auto" : "smooth" });
    }
  }

  function seek(ms) {
    if (audio.hidden) return;
    audio.currentTime = Math.max(0, ms / 1000);
    audio.play().catch(() => {});
  }

  function drawTabs() {
    if (!available.length) {
      fill(tabs);
      return;
    }
    const buttons = available.map((tier) =>
      h(
        "button",
        {
          class: `tab ${tier.id === view.tier ? "active" : ""}`,
          type: "button",
          role: "tab",
          id: `tab-${tier.id}`,
          "aria-controls": body.id,
          "aria-selected": String(tier.id === view.tier),
          tabindex: tier.id === view.tier ? "0" : "-1",
          onClick: () => selectTier(tier.id),
          onKeydown: (event) => {
            const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
            if (!step) return;
            event.preventDefault();
            const index = (available.findIndex((t) => t.id === view.tier) + step + available.length) % available.length;
            selectTier(available[index].id);
            tabs.querySelector(`#tab-${available[index].id}`)?.focus();
          },
        },
        tier.label,
      ),
    );
    fill(tabs, buttons);
  }

  function selectTier(tierId) {
    view.tier = tierId;
    view.current = -1;
    history.replaceState(null, "", hashFor("recording", id, { tier: tierId }));
    for (const tab of tabs.children) {
      const active = tab.id === `tab-${tierId}`;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
    }
    drawTools();
    drawBody();
    drawHeader();
  }

  function drawTools() {
    const tier = TIERS.find((t) => t.id === view.tier);
    const transcript = view.transcripts[view.tier];
    aboutLine.textContent = tier?.about || "";
    aboutLine.title = transcript?.model_used || "";
    const parts = [];
    if (transcript) {
      const marks = view.tier === "raw" ? summaryOf(transcript) : null;
      if (marks && (marks.fillers || marks.stammers)) {
        parts.push(
          h("label", { class: "check" }, h("input", { type: "checkbox", name: "fillers", checked: view.fillers, onChange: (e) => ((view.fillers = e.target.checked), drawBody()) }), `Fillers (${marks.fillers})`),
          h("label", { class: "check" }, h("input", { type: "checkbox", name: "repeats", checked: view.stammers, onChange: (e) => ((view.stammers = e.target.checked), drawBody()) }), `Repeats and pauses (${marks.stammers})`),
        );
      } else if (view.tier !== "raw" && view.transcripts.raw) {
        parts.push(h("span", { class: "muted" }, "Filler and stammer marks are shown on the Raw version."));
      }
      if (!audio.hidden && transcript.segments?.length) {
        parts.push(h("label", { class: "check" }, h("input", { type: "checkbox", name: "follow", checked: view.follow, onChange: (e) => (view.follow = e.target.checked) }), "Follow the audio"));
      }
    }
    fill(tools, parts);
  }

  function summaryOf(transcript) {
    return { fillers: (transcript.fillers || []).length, stammers: (transcript.stammers || []).length };
  }

  function drawBody() {
    const transcript = view.transcripts[view.tier];
    view.rows = [];
    view.starts = [];
    view.current = -1;
    if (!transcript) {
      fill(body, h("p", { class: "muted" }, recording().status === "done" ? "There is no transcript." : "There is no transcript yet."));
      return;
    }
    body.setAttribute("aria-labelledby", `tab-${view.tier}`);
    const segments = transcript.segments || [];
    if (!segments.length) {
      fill(body, transcript.text?.trim() ? h("p", { class: "plain" }, transcript.text) : h("p", { class: "muted" }, "No speech was found in this recording."));
      return;
    }
    const marksBySegment = view.tier === "raw" ? groupMarks(transcript) : new Map();
    const rows = segments.map((segment, index) => {
      const marks = marksBySegment.get(index) || { spans: [], pauses: [] };
      const time = formatDuration(segment.start_ms / 1000);
      const stamp = h("span", { class: "stamp" }, time);
      const text = h("span", { class: "segment-text" }, ...annotate(segment.text, marks));
      if (audio.hidden) return h("p", { class: "segment" }, stamp, text);
      return h("button", {
        class: "segment", type: "button", "aria-label": `Play from ${time}. ${text.textContent}`,
        onClick: (event) => (event.detail === 0 || selectedNothing()) && seek(segment.start_ms),
      }, stamp, text);
    });
    view.rows = rows;
    view.starts = segments.map((segment) => segment.start_ms);
    fill(body, rows);
    if (audio.currentTime > 0) onTime();
  }

  function selectedNothing() {
    return !window.getSelection()?.toString();
  }

  function groupMarks(transcript) {
    const grouped = new Map();
    const entry = (index) => {
      if (!grouped.has(index)) grouped.set(index, { spans: [], pauses: [] });
      return grouped.get(index);
    };
    if (view.fillers) {
      for (const filler of transcript.fillers || []) {
        if (filler.start_char === null || filler.start_char === undefined) continue;
        entry(filler.seg_index).spans.push({ start: filler.start_char, end: filler.end_char, kind: "filler", label: `Filler word: “${filler.filler_text}”` });
      }
    }
    if (view.stammers) {
      for (const stammer of transcript.stammers || []) {
        if (stammer.pattern_type === "pause" || stammer.start_char === null || stammer.start_char === undefined) {
          entry(stammer.seg_index).pauses.push({ seconds: (stammer.end_ms - stammer.start_ms) / 1000 });
        } else {
          entry(stammer.seg_index).spans.push({ start: stammer.start_char, end: stammer.end_char, kind: "stammer", label: `${PATTERN_LABELS[stammer.pattern_type] || "Stammer"}: “${stammer.raw_text}”` });
        }
      }
    }
    return grouped;
  }

  function annotate(text, marks) {
    const characters = Array.from(text || "");
    const kinds = new Array(characters.length).fill(null);
    const labels = new Array(characters.length).fill("");
    for (const span of marks.spans) {
      const end = Math.min(characters.length, span.end ?? span.start);
      for (let position = Math.max(0, span.start); position < end; position += 1) {
        if (kinds[position] === "stammer" && span.kind === "filler") continue; // a repeat is the more specific finding
        kinds[position] = span.kind;
        labels[position] = span.label;
      }
    }
    const nodes = [];
    let start = 0;
    while (start < characters.length) {
      let end = start + 1;
      while (end < characters.length && kinds[end] === kinds[start] && labels[end] === labels[start]) end += 1;
      const piece = characters.slice(start, end).join("");
      nodes.push(kinds[start] ? h("mark", { class: `hl hl-${kinds[start]}`, title: labels[start] }, piece) : piece);
      start = end;
    }
    for (const pause of marks.pauses) {
      nodes.push(" ", h("span", { class: "hl hl-pause", title: "A long pause in the speech" }, icon("pause", 12), `${pause.seconds.toFixed(1)} s`));
    }
    return nodes;
  }

  function drawJobArea() {
    view.watcher?.stop();
    const rec = recording();
    if (rec.job && (rec.status === "queued" || rec.status === "processing")) {
      const panel = jobPanel(rec.job, { onCancel: (job) => engine("cancel_job", { job_id: job.id }).catch((error) => toast(messageOf(error), "error")) });
      fill(jobArea, h("section", { class: "card" }, h("h2", {}, "Transcribing"), panel.node));
      view.watcher = watchJob(rec.job.id, panel.update);
      view.watcher.finished.then((final) => final && ctx.alive() && ctx.rerender()).catch(() => {});
    } else if (rec.status === "failed") {
      fill(jobArea, notice("error", "The transcription failed", rec.error || "Unknown problem.", [button("Try again", { icon: "refresh", onClick: () => transcribe(false) })]));
    } else if (rec.status === "recorded" && !view.transcripts.raw) {
      fill(jobArea, notice("info", "Not transcribed yet", "The audio is saved. Transcribe it when you are ready.", [button("Transcribe now", { variant: "primary", icon: "play", onClick: () => transcribe(false) })]));
    } else {
      fill(jobArea);
    }
  }

  async function transcribe(confirmFirst) {
    if (confirmFirst) {
      const yes = await confirmDialog({
        title: "Transcribe this recording again?",
        message: "A new transcript replaces all three versions (raw, clean and rephrased). Tags stay as they are.",
        confirmLabel: "Transcribe again",
      });
      if (!yes) return;
    }
    try {
      await engine("process", { recording_id: id });
      ctx.rerender();
    } catch (error) {
      const missing = missingModelFrom(error);
      if (missing) {
        fill(jobArea, modelCard({ model: missing.model, sizeMb: missing.sizeMb, recordingId: id, onDone: () => ctx.alive() && ctx.rerender() }));
      } else {
        toast(messageOf(error), "error");
      }
    }
  }

  async function remove() {
    const yes = await confirmDialog({
      title: "Delete this recording?",
      message: "The audio and every version of the transcript are deleted from this computer. This cannot be undone.",
      confirmLabel: "Delete",
      danger: true,
    });
    if (!yes) return;
    try {
      await engine("delete_recording", { recording_id: id });
      toast("Recording deleted.", "ok");
      ctx.navigate(hashFor("history"));
    } catch (error) {
      toast(messageOf(error), "error");
    }
  }

  async function loadTagNames() {
    try {
      const tags = await engine("list_tags");
      view.tagNames = tags.map((tag) => tag.name);
      drawTags();
    } catch {
      // Suggestions are optional.
    }
  }

  function drawTags() {
    const tags = recording().tags || [];
    const input = h("input", { type: "text", id: "new-tag", name: "new-tag", maxlength: "40", placeholder: "Add a tag…", list: "tag-suggestions", autocomplete: "off", "aria-label": "New tag" });
    const add = async () => {
      const name = input.value.trim();
      if (!name) return;
      try {
        const result = await engine("tag_recording", { recording_id: id, tag: name });
        recording().tags = result.tags;
        drawTags();
        document.getElementById("new-tag")?.focus();
      } catch (error) {
        toast(messageOf(error), "error");
      }
    };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        add();
      }
    });
    const list = tags.map((name) =>
      h(
        "span",
        { class: "chip chip-tag" },
        name,
        h(
          "button",
          {
            class: "chip-x",
            type: "button",
            "aria-label": `Remove the tag ${name}`,
            onClick: async () => {
              try {
                recording().tags = (await engine("untag_recording", { recording_id: id, tag: name })).tags;
                drawTags();
              } catch (error) {
                toast(messageOf(error), "error");
              }
            },
          },
          icon("x", 12),
        ),
      ),
    );
    fill(
      tagArea,
      h("h2", { id: "tags-heading" }, "Tags"),
      h("div", { class: "chip-row" }, list),
      h("div", { class: "row tag-form" }, input, button("Add", { icon: "tag", onClick: add })),
      h("datalist", { id: "tag-suggestions" }, view.tagNames.filter((name) => !tags.includes(name)).map((name) => h("option", { value: name }))),
    );
  }

  return () => {
    view.watcher?.stop();
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
  };
}
