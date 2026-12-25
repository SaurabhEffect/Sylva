// Settings are validated and saved by the engine; rejected values stay visible.

import { engine, engineRestart, engineStatus, messageOf } from "../api.js";
import { jobPanel, watchJob } from "../jobs.js";
import { button, chip, confirmDialog, fill, h, notice, toast, toggle } from "../ui.js";
import { copyText, debounce, formatBytes, formatDateTime, formatMegabytes } from "../util.js";

const HINGLISH_PROMPT = "Aaj hum Hinglish mein baat karenge. Main office jaa raha hoon, tum kab aaoge? Yeh project ka update hai.";

export async function mount(root, ctx) {
  let loaded;
  try {
    const [payload, models, info, devices, backups, status] = await Promise.all([
      engine("get_settings"),
      engine("list_models").catch(() => []),
      engine("get_info").catch(() => null),
      engine("list_input_devices").catch(() => []),
      engine("list_backups").catch(() => []),
      engineStatus().catch(() => null),
    ]);
    loaded = { payload, models, info, devices, backups, status };
  } catch (error) {
    if (!ctx.alive()) return undefined;
    fill(root, h("header", { class: "page-head" }, h("h1", {}, "Settings")), notice("error", "Settings could not be loaded", messageOf(error), [button("Try again", { icon: "refresh", onClick: ctx.rerender })]));
    return undefined;
  }
  if (!ctx.alive()) return undefined;

  const state = {
    settings: loaded.payload.settings,
    choices: loaded.payload.choices || {},
    runtime: loaded.payload.runtime || {},
    models: loaded.models,
    info: loaded.info,
    devices: loaded.devices,
    backups: loaded.backups,
    status: loaded.status,
  };
  const watchers = new Set();
  const controls = new Map();
  const errors = new Map();
  const saveLine = h("p", { class: "save-line", role: "status" }, "Changes save automatically");
  const sections = h("div", { class: "settings-sections" });
  const jump = h("select", { name: "section", "aria-label": "Jump to settings section" },
    h("option", { value: "" }, "Jump to…"));

  fill(
    root,
    h("header", { class: "page-head with-action settings-head" }, h("h1", {}, "Settings"), saveLine, jump),
    sections,
  );

  let queue = Promise.resolve();
  const save = (changes) => {
    queue = queue.then(() => commit(changes));
    return queue;
  };

  async function commit(changes) {
    say("Saving…");
    for (const key of Object.keys(changes)) showError(key, "");
    try {
      applyPayload(await engine("update_settings", { settings: changes }));
      say("All changes are saved.", "ok");
      return true;
    } catch (error) {
      const key = error.details?.field;
      if (key && errors.has(key)) showError(key, error.message);
      else toast(error.message, "error");
      say(`Not saved: ${error.message}`, "error");
      syncControls();
      return false;
    }
  }

  function applyPayload(payload) {
    state.settings = payload.settings;
    state.choices = payload.choices || state.choices;
    state.runtime = payload.runtime || state.runtime;
    syncControls();
    drawMemory();
    drawModels();
  }

  function say(text, kind = "") {
    saveLine.textContent = text;
    saveLine.className = `save-line ${kind}`;
  }

  function showError(key, text) {
    const node = errors.get(key);
    if (!node) return;
    node.textContent = text;
    node.hidden = !text;
  }

  function syncControls() {
    for (const [key, setter] of controls) setter(state.settings[key]);
  }

  let counter = 0;
  const idFor = (key) => `setting-${key}-${(counter += 1)}`;

  function wrap(key, label, control, help) {
    const id = idFor(key);
    control.id = id;
    control.name = key;
    control.autocomplete = "off";
    const problem = h("p", { class: "field-error", role: "alert", hidden: true });
    errors.set(key, problem);
    const helpNode = help ? h("p", { class: "help", id: `${id}-help` }, help) : null;
    if (helpNode) control.setAttribute("aria-describedby", `${id}-help`);
    return h("div", { class: "field" }, h("label", { for: id }, label), control, helpNode, problem);
  }

  function selectField(key, label, options, help) {
    const select = h("select", { onChange: () => save({ [key]: select.value }) }, options.map((option) => h("option", { value: option.value }, option.label)));
    const show = (value) => {
      const text = String(value ?? "");
      if (![...select.options].some((option) => option.value === text)) select.append(h("option", { value: text }, text));
      select.value = text;
    };
    controls.set(key, show);
    show(state.settings[key]);
    return wrap(key, label, select, help);
  }

  function numberField(key, label, { min, max, help }) {
    const input = h("input", { type: "number", min: String(min), max: String(max), step: "1", inputmode: "numeric" });
    const send = () => {
      if (input.value === "") return controls.get(key)(state.settings[key]);
      return save({ [key]: Number(input.value) });
    };
    input.addEventListener("change", send);
    controls.set(key, (value) => {
      if (document.activeElement !== input) input.value = String(value ?? "");
    });
    input.value = String(state.settings[key] ?? "");
    return wrap(key, label, input, help);
  }

  function textField(key, label, { help, multiline = false, maxlength, placeholder } = {}) {
    const input = multiline ? h("textarea", { rows: "3" }) : h("input", { type: "text", autocomplete: "off", spellcheck: "false" });
    if (maxlength) input.setAttribute("maxlength", String(maxlength));
    if (placeholder) input.setAttribute("placeholder", placeholder);
    const later = debounce(() => save({ [key]: input.value }), 800);
    input.addEventListener("input", later);
    input.addEventListener("change", () => later.flush());
    controls.set(key, (value) => {
      if (document.activeElement !== input) input.value = String(value ?? "");
    });
    input.value = String(state.settings[key] ?? "");
    const node = wrap(key, label, input, help);
    if (maxlength) {
      const count = h("span", { class: "help counter" });
      const update = () => (count.textContent = `${input.value.length} of ${maxlength} characters`);
      input.addEventListener("input", update);
      update();
      node.append(count);
    }
    return node;
  }

  function switchField(key, label, help) {
    const control = toggle(label, Boolean(state.settings[key]), (checked) => save({ [key]: checked }), help);
    control.control.name = key;
    controls.set(key, (value) => {
      control.control.checked = Boolean(value);
    });
    const problem = h("span", { class: "field-error", role: "alert", hidden: true });
    errors.set(key, problem);
    control.append(problem);
    return control;
  }

  const card = (title, ...children) => {
    const heading = h("h2", { tabindex: "-1" }, title);
    jump.append(h("option", { value: title }, title));
    return h("section", { class: "settings-section", "aria-label": title }, heading, ...children);
  };
  const modelHint = h("div", { class: "stack tight" });

  function modelOptions() {
    const names = state.choices.model_size || [];
    return names.map((name) => {
      const known = state.models.find((model) => model.kind === "asr" && model.name === name);
      const suffix = known ? (known.installed ? " · downloaded" : ` · not downloaded (${formatMegabytes(known.size_mb)})`) : "";
      return { value: name, label: `${name}${suffix}` };
    });
  }

  const modelSelectField = selectField("model_size", "Speech model", modelOptions(), null);
  const languageField = selectField(
    "language",
    "Language",
    (state.choices.languages || [{ code: "", label: "Auto-detect" }]).map((language) => ({ value: language.code, label: language.label })),
    "Use auto-detect for mixed speech, or choose the language you expect.",
  );

  function drawModelHint() {
    const wanted = state.settings.model_size;
    const model = state.models.find((item) => item.kind === "asr" && item.name === wanted);
    const parts = [];
    if (model) {
      parts.push(h("p", { class: "help" }, `${model.description} Estimated memory use is ${formatMegabytes(model.ram_mb)}.`));
      if (!model.installed) {
        parts.push(h("p", { class: "help" }, "Download it in Models or when you first transcribe."));
      }
    }
    fill(modelHint, parts);
  }

  const speechCard = card(
    "Speech to text",
    modelSelectField,
    modelHint,
    languageField,
    textField("initial_prompt", "Vocabulary hint", {
      multiline: true,
      maxlength: 500,
      help: "Add names, places and terms the way you want them spelled.",
      placeholder: "For example, Sylva, Bengaluru, WebView2…",
    }),
    h(
      "div",
      { class: "preset" },
      h("div", {}, h("strong", {}, "Hinglish in English letters"), h("span", { class: "tag-experimental" }, "Experimental"), h("p", { class: "help" }, "Sets the language to Hindi and replaces your vocabulary hint with a Hinglish example. Results vary.")),
      button("Use this preset", {
        onClick: async () => {
          if (await save({ language: "hi", initial_prompt: HINGLISH_PROMPT })) toast("Hinglish preset applied. Set Language back to Auto-detect and clear the hint to undo it.", "ok");
        },
      }),
    ),
    h(
      "details",
      {},
      h("summary", {}, "Advanced"),
      h(
        "div",
        { class: "stack" },
        textField("model_path", "Model folder or Hugging Face id", { help: "Optional. A folder with a converted CTranslate2 model, or a model id. Overrides the speech model above." }),
        numberField("beam_size", "Beam size", { min: 1, max: 10, help: "Higher is slightly more accurate and slower. Memory-saver mode always uses 1." }),
        numberField("cpu_threads", "CPU threads", { min: 0, max: 64, help: "0 chooses automatically." }),
        selectField("device", "Device", (state.choices.device || ["cpu", "cuda", "auto"]).map((value) => ({ value, label: value })), "CPU works everywhere. CUDA needs an NVIDIA graphics card and its libraries."),
        selectField("compute_type", "Number format", (state.choices.compute_type || ["int8"]).map((value) => ({ value, label: value })), "int8 uses the least memory and is the right choice for most computers."),
      ),
    ),
  );

  const memoryView = h("div", { class: "stack tight" });

  function lowMemoryChanges() {
    const total = state.runtime?.total_ram_mb;
    const model_size = total && total <= 2600 ? "tiny" : total && total <= 3400 ? "base" : "small";
    return { memory_saver_mode: true, ram_guard: true, device: "cpu", compute_type: "int8", beam_size: 1, idle_unload_seconds: 0, model_size };
  }

  function drawMemory() {
    const runtime = state.runtime || {};
    const rows = [];
    const add = (label, value) => value && rows.push(h("div", { class: "kv-row" }, h("dt", {}, label), h("dd", {}, value)));
    add("Memory in this computer", runtime.total_ram_mb ? formatMegabytes(runtime.total_ram_mb) : "");
    add("Free right now", runtime.available_ram_mb ? formatMegabytes(runtime.available_ram_mb) : "");
    add("Memory-saver mode", runtime.memory_saver_active ? "on" : "off");
    add("Model that will be used", runtime.model_size_effective ? `${runtime.model_size_effective}${runtime.model_downgraded ? ` (smaller than the ${runtime.model_size_requested} you chose, because memory is low)` : ""}` : "");
    add("Model memory (estimate)", runtime.model_ram_mb ? `about ${formatMegabytes(runtime.model_ram_mb)}` : "");
    add("Audio handled at a time", runtime.window_seconds ? `${runtime.window_seconds} seconds` : "");
    fill(memoryView, h("dl", { class: "kv" }, rows), (runtime.warnings || []).map((warning) => notice("warn", "", warning)));
  }

  const memoryCard = card(
    "Low memory",
    h("p", { class: "muted" }, "Sylva processes long recordings a few minutes at a time to limit memory use."),
    memoryView,
    h(
      "div",
      { class: "preset" },
      h("div", {}, h("strong", {}, "Settings for a 4 GB computer"), h("p", { class: "help" }, "Use a smaller model on CPU with int8, beam size 1 and memory saver. Free the model after each job.")),
      button("Apply", {
        onClick: async () => {
          if (await save(lowMemoryChanges())) toast("Low-memory settings applied. You can change any of them below.", "ok");
        },
      }),
    ),
    switchField("memory_saver_mode", "Memory-saver mode", "Smaller audio windows, beam size 1, and the model is freed when idle."),
    switchField("ram_guard", "Use a smaller model if memory is short", "Only switches to a smaller model that is already downloaded. It never downloads anything by itself."),
    numberField("idle_unload_seconds", "Free the model after this many seconds of rest", { min: 0, max: 3600, help: "0 frees it right after each job. Loading again takes a few seconds." }),
    h(
      "div",
      { class: "row" },
      button("Free memory now", {
        icon: "refresh",
        onClick: async () => {
          try {
            const result = await engine("unload_models");
            toast(result.busy ? "A transcription is running, so nothing was freed." : `Freed ${formatMegabytes(result.freed_mb || 0)}.`, "ok");
            refreshInfo();
          } catch (error) {
            toast(messageOf(error), "error");
          }
        },
      }),
    ),
  );

  const llmChoices = () => [
    { value: "", label: "Rule-based (uses no extra memory)" },
    ...state.models.filter((model) => model.kind === "llm").map((model) => ({ value: model.name, label: `${model.label}${model.installed ? "" : " · not downloaded"}` })),
  ];

  const cleanupCard = card(
    "Text clean-up",
    switchField("filler_detection", "Find filler words", "“um”, “uh”, “matlab”, “basically” and similar, marked in the Raw version."),
    switchField("stammer_detection", "Find repeats and long pauses", "Repeated words, stutters and pauses of more than a second."),
    switchField("rephrase_enabled", "Make a Rephrased version", "Tidies the text into sentences and paragraphs."),
    selectField(
      "rephrase_model",
      "How to rephrase",
      llmChoices(),
      "Rule-based tidying is fast, private and works for Hindi and English. Small AI models can rewrite text more freely, but they are unreliable for Hindi and need extra memory, so they are not suitable for 4 GB computers.",
    ),
  );

  const deviceOptions = [{ value: "", label: "System default" }, ...state.devices.map((device) => ({ value: device.name, label: `${device.name}${device.default ? " (default)" : ""}` }))];
  const audioCard = card(
    "Recording and audio",
    selectField("input_device", "Microphone", deviceOptions, state.devices.length ? "Used when you press Record." : "No microphone was found."),
    switchField("keep_raw_audio", "Keep the original audio", "The file as it was recorded or imported. At least one of the two audio options must stay on."),
    switchField("keep_processed_audio", "Keep the converted audio", "The 16 kHz mono copy used for transcribing and playback."),
  );

  const modelList = h("div", { class: "stack tight" });

  function drawModels() {
    const select = modelSelectField.querySelector("select");
    select.replaceChildren(...modelOptions().map((option) => h("option", { value: option.value }, option.label)));
    if (![...select.options].some((option) => option.value === state.settings.model_size)) select.append(h("option", { value: state.settings.model_size }, state.settings.model_size));
    select.value = state.settings.model_size;
    drawModelHint();
    fill(
      modelList,
      state.models.map((model) => modelRow(model)),
    );
  }

  function modelRow(model) {
    const selected = model.kind === "asr" ? state.settings.model_size === model.name : state.settings.rephrase_model === model.name;
    const slot = h("div", {});
    const actions = h("div", { class: "row" });
    if (model.installed) {
      if (!selected) {
        actions.append(button("Use this one", { onClick: () => save(model.kind === "asr" ? { model_size: model.name } : { rephrase_model: model.name }) }));
      }
      actions.append(
        button("Delete", {
          variant: "quiet",
          icon: "trash",
          onClick: async () => {
            const yes = await confirmDialog({ title: `Delete ${model.label}?`, message: "The model file is removed from this computer. You can download it again later.", confirmLabel: "Delete", danger: true });
            if (!yes) return;
            try {
              const result = await engine("delete_model", { name: model.name });
              toast(`Deleted. ${formatBytes(result.freed_bytes || 0)} freed.`, "ok");
              await refreshModels();
            } catch (error) {
              toast(messageOf(error), "error");
            }
          },
        }),
      );
    } else if (model.downloadable) {
      const download = button(`Download (${formatMegabytes(model.size_mb)})`, { icon: "download", onClick: () => startDownload(model, download, slot) });
      actions.append(download);
    } else {
      actions.append(h("span", { class: "muted" }, "Needs the optional download packages (see the README)."));
    }
    return h(
      "div",
      { class: "model-row" },
      h(
        "div",
        { class: "model-info" },
        h("strong", {}, model.label),
        model.installed ? chip("Downloaded", "ok") : chip("Not downloaded"),
        selected ? chip("Selected", "accent") : null,
        h("p", { class: "help" }, model.description),
        h("p", { class: "help" }, `${formatMegabytes(model.size_mb)} on disk · ${formatMegabytes(model.ram_mb)} RAM`),
      ),
      actions,
      slot,
    );
  }

  async function startDownload(model, trigger, slot) {
    trigger.disabled = true;
    try {
      const { job } = await engine("download_model", { name: model.name });
      const panel = jobPanel(job, { title: `Downloading ${model.label}` });
      fill(slot, panel.node);
      const watcher = watchJob(job.id, panel.update);
      watchers.add(watcher);
      const final = await watcher.finished;
      watchers.delete(watcher);
      if (!ctx.alive() || !final) return;
      if (final.status === "done") toast(`${model.label} is ready.`, "ok");
      else toast(final.error || "The download did not finish. Check your internet connection and try again.", "error");
      await refreshModels();
    } catch (error) {
      trigger.disabled = false;
      toast(messageOf(error), "error");
    }
  }

  async function refreshModels() {
    try {
      state.models = await engine("list_models");
      applyPayload(await engine("get_settings"));
    } catch (error) {
      toast(messageOf(error), "error");
    }
  }

  const modelsCard = card("Models", h("p", { class: "muted" }, "Download a model once to use it offline. Memory figures are estimates."), modelList);
  const backupList = h("div", { class: "stack tight" });
  const labelInput = h("input", { type: "text", name: "backup-label", maxlength: "40", placeholder: "For example, before-trip…", autocomplete: "off" });

  function drawBackups() {
    if (!state.backups.length) {
      fill(backupList, h("p", { class: "muted" }, "No backups yet."));
      return;
    }
    fill(
      backupList,
      state.backups.map((backup) =>
        h(
          "div",
          { class: "backup-row" },
          h("div", {}, h("strong", {}, backup.name), chip(backup.kind === "full" ? "Database and audio" : "Database"), h("p", { class: "help" }, `${formatDateTime(backup.created_at)} · ${formatBytes(backup.size_bytes)}${backup.kind === "full" ? ` · ${backup.audio_files_copied ?? 0} audio files` : ""}`)),
          button("Restore", {
            variant: "quiet",
            onClick: async () => {
              const yes = await confirmDialog({
                title: "Restore this backup?",
                message: "Your library becomes what it was in this backup. A safety copy of the current library is made first, so you can go back.",
                confirmLabel: "Restore",
              });
              if (!yes) return;
              try {
                const result = await engine("restore_backup", { name: backup.name });
                toast(`Restored ${result.recordings} recordings.`, "ok");
                ctx.rerender();
              } catch (error) {
                toast(messageOf(error), "error");
              }
            },
          }),
        ),
      ),
    );
  }

  async function backUp(mode, trigger) {
    trigger.disabled = true;
    say("Making a backup…");
    try {
      const payload = { mode };
      if (labelInput.value.trim()) payload.label = labelInput.value.trim();
      const result = await engine("backup", payload);
      toast(`Backup saved: ${result.db_path}`, "ok", 7000);
      say("Backup finished.", "ok");
      state.backups = await engine("list_backups");
      drawBackups();
    } catch (error) {
      say(`Backup failed: ${error.message}`, "error");
      toast(messageOf(error), "error");
    } finally {
      trigger.disabled = false;
    }
  }

  const dbBackup = button("Back up the database", { icon: "download", onClick: (event) => backUp("database", event.currentTarget) });
  const fullBackup = button("Back up everything", { icon: "download", onClick: (event) => backUp("full", event.currentTarget) });
  const backupCard = card(
    "Backups",
    h("p", { class: "muted" }, "The database holds your transcripts, tags and settings. “Everything” also copies the audio. Later backups only copy audio that is new."),
    textField("backup_dir", "Backup folder", { help: "Leave empty to use the backups folder inside Sylva's data folder." }),
    h("div", { class: "field" }, h("label", { for: "backup-label" }, "Name for the next backup"), Object.assign(labelInput, { id: "backup-label" })),
    h("div", { class: "row" }, dbBackup, fullBackup),
    h("h3", {}, "Saved backups"),
    backupList,
  );
  const aboutView = h("div", { class: "stack tight" });

  async function refreshInfo() {
    try {
      state.info = await engine("get_info");
      state.status = await engineStatus().catch(() => state.status);
      drawAbout();
    } catch {
      // The banner explains an unreachable engine.
    }
  }

  function drawAbout() {
    const info = state.info;
    if (!info) {
      fill(aboutView, notice("warn", "", "The engine did not answer."));
      return;
    }
    const capabilities = info.capabilities || {};
    const yes = (value) => (value ? "available" : "not installed");
    const rows = [
      ["Version", `${info.version} (protocol ${info.protocol})`],
      ["Computer", `${info.platform}, Python ${info.python}`],
      ["Data folder", info.data_root],
      ["Speech to text", capabilities.transcription ? "available" : `not installed. ${capabilities.transcription_error || ""}`],
      ["Microphone library", yes(capabilities.recording)],
      ["MP3, M4A and other formats", capabilities.audio_decode ? "available" : "not installed (WAV only)"],
      ["Rephrase model runtime", yes(capabilities.llm)],
      ["Memory used by Sylva", info.memory?.rss_mb ? formatMegabytes(info.memory.rss_mb) : ""],
      ["Engine process", state.status ? `${state.status.running ? "running" : "not running"}${state.status.pid ? `, pid ${state.status.pid}` : ""}${state.status.restarts ? `, restarted ${state.status.restarts} time(s)` : ""}` : ""],
    ].filter(([, value]) => value);
    fill(
      aboutView,
      h("dl", { class: "kv" }, rows.map(([label, value]) => h("div", { class: "kv-row" }, h("dt", {}, label), h("dd", {}, value)))),
      (info.warnings || []).map((warning) => notice("warn", "", warning)),
    );
  }

  const aboutCard = card(
    "About and health",
    aboutView,
    h("p", { class: "help" }, "Sylva has no account, no analytics and no background network use. The only time it goes online is when you press Download for a model."),
    h(
      "div",
      { class: "row" },
      button("Copy diagnostics", {
        icon: "copy",
        onClick: async () => {
          const settings = { ...state.settings };
          delete settings.initial_prompt; // the vocabulary hint can hold names
          const text = JSON.stringify({ info: state.info, engine: state.status, settings }, null, 2);
          toast((await copyText(text)) ? "Diagnostics copied. They include folder paths, so check them before sharing." : "Could not copy.", "info", 6000);
        },
      }),
      button("Restart engine", {
        icon: "refresh",
        onClick: async (event) => {
          const trigger = event.currentTarget;
          trigger.disabled = true;
          try {
            await engineRestart();
            await engine("ping");
            toast("The engine was restarted.", "ok");
            ctx.rerender();
          } catch (error) {
            trigger.disabled = false;
            toast(messageOf(error), "error");
          }
        },
      }),
    ),
  );

  fill(sections, speechCard, memoryCard, cleanupCard, audioCard, modelsCard, backupCard, aboutCard);
  jump.addEventListener("change", () => {
    const section = sections.children[jump.selectedIndex - 1];
    if (!section) return;
    section.querySelector("h2").focus({ preventScroll: true });
    section.scrollIntoView({ block: "start" });
    jump.selectedIndex = 0;
  });
  drawMemory();
  drawModels();
  drawBackups();
  drawAbout();
  syncControls();

  return () => {
    for (const watcher of watchers) watcher.stop();
  };
}
