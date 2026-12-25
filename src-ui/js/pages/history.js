// Recording history, tag filters, and live transcription progress.

import { engine, messageOf } from "../api.js";
import { button, chip, emptyState, fill, h, icon, loading, notice, progressBar, setProgress } from "../ui.js";
import { dayLabel, formatDuration, formatTime, hashFor, languageName, plural } from "../util.js";

const PAGE_SIZE = 50;
const REFRESH_MS = 2000;

const STATUS_LABELS = {
  recorded: "Not transcribed",
  queued: "Waiting",
  processing: "Transcribing",
  done: "Done",
  failed: "Failed",
};

export async function mount(root, ctx) {
  const filters = { tag: ctx.query.tag || "", status: ctx.query.status || "" };
  const state = { items: [], total: 0, timer: null, refreshing: false };
  const list = h("div", { class: "recording-list" });
  const more = h("div", { class: "row center" });
  const count = h("span", { class: "muted", role: "status" });
  const tagBar = h("div", { class: "chip-row", role: "group", "aria-label": "Filter by tag" });
  const statusSelect = h(
    "select",
    { id: "status-filter", name: "status", "aria-label": "Filter by status", onChange: () => ctx.navigate(address({ status: statusSelect.value })) },
    ...[["", "All recordings"], ["done", "Transcribed"], ["recorded", "Not transcribed"], ["failed", "Failed"]].map(([value, label]) =>
      h("option", { value, selected: value === filters.status }, label),
    ),
  );

  fill(
    root,
    h("header", { class: "page-head with-action" }, h("div", { class: "row" }, h("h1", {}, "History"), count), statusSelect),
    tagBar,
    list,
    more,
  );

  function address(change) {
    const next = { ...filters, ...change };
    const query = {};
    if (next.tag) query.tag = next.tag;
    if (next.status) query.status = next.status;
    return hashFor("history", null, Object.keys(query).length ? query : null);
  }

  // Load history
  function request(offset, limit) {
    const payload = { limit, offset };
    if (filters.tag) payload.tag = filters.tag;
    if (filters.status) payload.status = filters.status;
    return engine("list_recordings", payload);
  }

  async function loadTags() {
    try {
      const tags = await engine("list_tags");
      if (!ctx.alive()) return;
      const all = h("a", { class: `chip chip-filter ${filters.tag ? "" : "active"}`, href: address({ tag: "" }), "aria-current": filters.tag ? null : "true" }, "All");
      const items = tags.map((tag) =>
        h(
          "a",
          { class: `chip chip-filter ${filters.tag === tag.name ? "active" : ""}`, href: address({ tag: tag.name }), "aria-current": filters.tag === tag.name ? "true" : null },
          `${tag.name} · ${tag.count}`,
        ),
      );
      fill(tagBar, tags.length || filters.tag ? [all, ...items] : []);
    } catch {
      // Tags are a convenience; the list still works without them.
    }
  }

  async function loadFirst() {
    fill(list, loading());
    try {
      const page = await request(0, PAGE_SIZE);
      if (!ctx.alive()) return;
      state.items = page.items;
      state.total = page.total;
      draw();
    } catch (error) {
      if (!ctx.alive()) return;
      fill(list, notice("error", "The history could not be loaded", messageOf(error), [button("Try again", { icon: "refresh", onClick: loadFirst })]));
      fill(more);
    }
  }

  async function loadMore(trigger) {
    trigger.disabled = true;
    try {
      const page = await request(state.items.length, PAGE_SIZE);
      if (!ctx.alive()) return;
      state.items = state.items.concat(page.items);
      state.total = page.total;
      draw();
    } catch (error) {
      trigger.disabled = false;
      fill(more, notice("error", "Could not load more", messageOf(error)));
    }
  }

  function schedule() {
    clearTimeout(state.timer);
    const active = state.items.some((item) => item.status === "queued" || item.status === "processing");
    if (!active || !ctx.alive()) return;
    state.timer = setTimeout(async () => {
      if (state.refreshing) return;
      state.refreshing = true;
      try {
        const page = await request(0, Math.min(200, Math.max(PAGE_SIZE, state.items.length)));
        if (!ctx.alive()) return;
        state.items = page.items;
        state.total = page.total;
        draw();
      } catch {
        schedule();
      } finally {
        state.refreshing = false;
      }
    }, REFRESH_MS);
  }

  function draw() {
    const filtered = Boolean(filters.tag || filters.status);
    count.textContent = state.total ? plural(state.total, "recording") : "";
    if (!state.items.length) {
      fill(
        list,
        filtered
          ? emptyState("Nothing matches this filter", "Try another tag or status.", h("a", { class: "btn", href: "#/history" }, "Show everything"))
          : emptyState("No recordings yet", "Record something or import an audio file, and it will appear here.", h("a", { class: "btn btn-primary", href: "#/record" }, "Go to Record")),
      );
      fill(more);
      return;
    }
    const rows = [];
    let lastDay = "";
    for (const item of state.items) {
      const day = dayLabel(item.created_at);
      if (day !== lastDay) {
        rows.push(h("h2", { class: "day-heading" }, day));
        lastDay = day;
      }
      rows.push(row(item));
    }
    fill(list, rows);
    if (state.items.length < state.total) {
      const left = state.total - state.items.length;
      fill(more, button(`Show ${Math.min(left, PAGE_SIZE)} more`, { onClick: (event) => loadMore(event.currentTarget) }));
    } else {
      fill(more);
    }
    schedule();
  }

  function row(item) {
    const title = item.original_name || (item.source === "microphone" ? "Recording" : "Imported audio");
    const working = item.status === "queued" || item.status === "processing";
    const preview =
      item.status === "failed"
        ? item.error || "The transcription failed. Open the recording to try again."
        : item.preview || (working ? "Working on it…" : "No transcript yet.");
    const meta = h("div", { class: "row-meta" }, h("span", { class: "duration" }, formatDuration(item.duration_seconds)));
    const status = STATUS_LABELS[item.status] || item.status;
    if (item.status !== "done") meta.append(chip(working && item.job ? `${status} ${Math.round((item.job.progress || 0) * 100)}%` : status, `status-${item.status}`));
    if (item.status === "done" && item.language) meta.append(h("span", { class: "muted" }, languageName(item.language)));
    let bar = null;
    if (working) {
      bar = progressBar(item.status === "queued" ? null : item.job?.progress ?? 0, `Progress of ${title}`);
      if (item.job) setProgress(bar, item.status === "queued" ? null : item.job.progress);
    }
    return h(
      "a",
      { class: `recording-row status-${item.status}`, href: hashFor("recording", item.id) },
      icon(item.source === "microphone" ? "mic" : "waveform", 20),
      h(
        "div",
        { class: "row-main" },
        h("div", { class: "row-title" }, h("strong", {}, title), h("span", { class: "muted" }, formatTime(item.created_at)),
          item.tags?.length ? h("div", { class: "chip-row" }, item.tags.map((tag) => chip(tag, "tag"))) : null),
        h("p", { class: "row-preview" }, preview),
        bar,
      ),
      meta,
    );
  }

  await Promise.all([loadTags(), loadFirst()]);
  return () => clearTimeout(state.timer);
}
