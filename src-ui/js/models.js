// Prompt users to download a missing speech model.

import { engine, messageOf } from "./api.js";
import { jobPanel, watchJob } from "./jobs.js";
import { button, h, notice, toast } from "./ui.js";
import { formatMegabytes } from "./util.js";

export function missingModelFrom(error) {
  const code = error?.error_code ?? error?.code;
  if (code !== "MODEL_MISSING") return null;
  const details = error.details || {};
  return { model: details.model || "small", sizeMb: details.size_mb };
}

export function modelCard({ model, sizeMb, recordingId, onDone }) {
  const slot = h("div", { class: "model-slot" });
  const size = sizeMb ? ` (about ${formatMegabytes(sizeMb)})` : "";
  const action = button(`Download the ${model} model${size}`, { variant: "primary", icon: "download", onClick: start });
  const card = h(
    "div",
    { class: "card model-card" },
    h("h3", {}, "A speech model is needed"),
    h(
      "p",
      {},
      `Sylva turns speech into text with the “${model}” model. It is downloaded once, from Hugging Face, and ` +
        "kept on this computer. After that Sylva works completely offline. Nothing is downloaded until you press the button.",
    ),
    h("div", { class: "row" }, action),
    slot,
  );

  async function start() {
    action.disabled = true;
    slot.replaceChildren();
    try {
      const { job } = await engine("download_model", { name: model });
      const panel = jobPanel(job, { title: `Downloading ${model}` });
      slot.replaceChildren(panel.node);
      const watcher = watchJob(job.id, panel.update);
      const final = await watcher.finished;
      if (!final || final.status !== "done") {
        action.disabled = false;
        slot.replaceChildren(failure(final));
        return;
      }
      let processJob = null;
      if (recordingId) {
        try {
          processJob = (await engine("process", { recording_id: recordingId })).job;
        } catch (error) {
          toast(`The model is ready, but the recording could not be processed: ${messageOf(error)}`, "error");
        }
      }
      card.replaceChildren(notice("ok", "The model is ready", processJob ? "Transcribing your recording now." : "You can transcribe recordings now."));
      onDone?.({ job: processJob });
    } catch (error) {
      action.disabled = false;
      slot.replaceChildren(notice("error", "The download did not start", messageOf(error)));
    }
  }

  return card;
}

function failure(job) {
  const offline = job?.error_code === "MODEL_DOWNLOAD_FAILED" || !job;
  return notice(
    "error",
    "The download failed",
    h(
      "div",
      {},
      h("p", {}, job?.error || "The download did not finish."),
      offline
        ? h(
            "p",
            {},
            "Downloading needs an internet connection, only this once. You can also copy a converted Whisper model into " +
              "a folder and choose it in Settings (Model folder).",
          )
        : null,
    ),
  );
}
