// Poll background jobs and render their progress.

import { engine, normalizeError } from "./api.js";
import { button, h, progressBar, setProgress } from "./ui.js";
import { sleep } from "./util.js";

export const TERMINAL = new Set(["done", "failed", "cancelled"]);

const STAGES = {
  queued: "Waiting for its turn",
  preparing: "Preparing the audio",
  analyzing: "Finding the speech",
  transcribing: "Turning speech into text",
  cleaning: "Cleaning up the text",
  rephrasing: "Tidying the wording",
  saving: "Saving",
  downloading: "Downloading",
  done: "Done",
};

export function stageLabel(stage) {
  return STAGES[stage] || "Working";
}

export function watchJob(jobId, onUpdate, { interval = 1000 } = {}) {
  let stopped = false;
  const finished = (async () => {
    let failures = 0;
    while (!stopped) {
      try {
        const job = await engine("get_job", { job_id: jobId });
        failures = 0;
        if (stopped) return null;
        onUpdate(job);
        if (TERMINAL.has(job.status)) return job;
      } catch (raw) {
        const error = normalizeError(raw);
        failures += 1;
        if (error.code === "NOT_FOUND" || failures >= 5) throw error;
      }
      await sleep(interval);
    }
    return null;
  })();
  return {
    stop() {
      stopped = true;
    },
    finished,
  };
}

export function describeJob(job) {
  if (job.status === "queued") {
    return job.queue_position > 0 ? `Waiting in line (${job.queue_position} ahead)` : "Waiting to start";
  }
  if (job.status === "failed") return job.error || "It did not finish.";
  if (job.status === "cancelled") return "Stopped";
  if (job.status === "done") return "Finished";
  return job.message || stageLabel(job.stage);
}

export function jobPanel(initial, { onCancel, title } = {}) {
  let current = initial;
  const heading = h("strong", {});
  const detail = h("span", { class: "muted job-detail" });
  const bar = progressBar(null, "Progress");
  const notes = h("ul", { class: "job-notes" });
  const cancel = onCancel
    ? button("Cancel", {
        variant: "quiet",
        onClick: (event) => {
          event.currentTarget.disabled = true;
          onCancel(current);
        },
      })
    : null;
  const node = h("div", { class: "job" }, h("div", { class: "job-head" }, heading, cancel), detail, bar, notes);

  function update(job) {
    current = job;
    node.dataset.status = job.status;
    heading.textContent = title || (job.type === "download_model" ? `Downloading ${job.model || "model"}` : stageLabel(job.stage));
    detail.textContent = describeJob(job);
    const active = job.status === "queued" || job.status === "running";
    setProgress(bar, job.status === "queued" ? null : job.progress);
    bar.hidden = !active;
    if (cancel) {
      cancel.hidden = !active;
      if (active && job.status === "queued") cancel.disabled = false;
    }
    notes.replaceChildren(...(job.warnings || []).map((warning) => h("li", {}, warning)));
  }
  update(initial);
  return { node, update };
}
