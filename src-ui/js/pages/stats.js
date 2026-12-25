// Recording totals, activity, language mix, and storage.

import { engine, messageOf } from "../api.js";
import { button, emptyState, fill, h, loading, notice } from "../ui.js";
import { formatBytes, formatDate, formatSpan, languageName, plural } from "../util.js";

export async function mount(root, ctx) {
  const body = h("div", { class: "sections" }, loading());
  fill(
    root,
    h(
      "header",
      { class: "page-head with-action" },
      h("h1", {}, "Statistics"),
      button("Refresh", { variant: "quiet", icon: "refresh", onClick: load }),
    ),
    body,
  );

  async function load() {
    fill(body, loading());
    try {
      const stats = await engine("statistics");
      if (!ctx.alive()) return;
      draw(stats);
    } catch (error) {
      if (!ctx.alive()) return;
      fill(body, notice("error", "Statistics could not be calculated", messageOf(error), [button("Try again", { icon: "refresh", onClick: load })]));
    }
  }

  function draw(stats) {
    if (!stats.total_recordings) {
      fill(
        body,
        emptyState("Nothing to show yet", "Statistics appear once you have recorded or imported something.", h("a", { class: "btn btn-primary", href: "#/record" }, "Go to Record")),
        storageCard(stats.storage),
      );
      return;
    }
    fill(
      body,
      h(
        "div",
        { class: "stat-grid" },
        stat("Recordings", stats.total_recordings),
        stat("Total time", formatSpan(stats.total_duration_seconds)),
        stat("Average length", formatSpan(stats.average_duration_seconds)),
        stat("Filler words", stats.total_fillers || 0),
        stat("Repeats and pauses", stats.total_stammers || 0),
      ),
      h("p", { class: "help completion" }, `${stats.completed || 0} of ${stats.total_recordings} recordings transcribed${stats.failed ? ` · ${stats.failed} failed` : ""}`),
      activityCard(stats.daily_activity || []),
      h(
        "div",
        { class: "two-up" },
        barCard("Filler words", (stats.filler_frequency || []).slice(0, 8).map((x) => ({ label: x.text, value: x.count })), (v) => plural(v, "time"), "No filler words were found."),
        barCard("Languages", (stats.languages || []).map((x) => ({ label: languageName(x.language) || x.language || "Unknown", value: x.count })), (v) => plural(v, "recording"), "No language information yet."),
      ),
      topWordsCard(stats.top_words || []),
      storageCard(stats.storage),
    );
  }

  await load();
  return undefined;
}

function stat(label, value) {
  return h("div", { class: "stat" }, h("p", { class: "stat-label" }, label), h("p", { class: "stat-value" }, value.toLocaleString()));
}

function continuous(days) {
  if (!days.length) return [];
  const byDate = new Map(days.map((day) => [day.date, day]));
  const dates = days.map((day) => day.date).sort();
  const result = [];
  const last = new Date(`${dates[dates.length - 1]}T00:00:00`);
  for (let cursor = new Date(`${dates[0]}T00:00:00`); cursor <= last; cursor.setDate(cursor.getDate() + 1)) {
    const key = `${cursor.getFullYear()}-${String(cursor.getMonth() + 1).padStart(2, "0")}-${String(cursor.getDate()).padStart(2, "0")}`;
    result.push(byDate.get(key) || { date: key, count: 0, duration: 0 });
  }
  return result.slice(-30);
}

function activityCard(rawDays) {
  const days = continuous(rawDays);
  const card = h("section", { class: "card activity", "aria-labelledby": "activity-heading" });
  let mode = "count";

  function draw() {
    const value = (day) => (mode === "count" ? Number(day.count || 0) : Number(day.duration || 0) / 60);
    const peak = Math.max(0, ...days.map(value)) || 1; // the tallest day fills the chart, whatever the unit
    const unit = (n) => (mode === "count" ? plural(Math.round(n), "recording") : `${n.toFixed(1)} min`);
    const interval = Math.max(1, Math.ceil(days.length / 6));
    const bars = days.map((day, index) => {
      const bar = h("div", { class: "bar", title: `${formatDate(`${day.date}T12:00:00`)}: ${unit(value(day))}` });
      bar.style.height = `${Math.max(value(day) > 0 ? 4 : 0, (value(day) / peak) * 100)}%`;
      const stamp = formatDate(`${day.date}T12:00:00`, { month: "short", day: "numeric" });
      return h("div", { class: "bar-slot", title: bar.title }, bar,
        index % interval === 0 ? h("span", { class: "bar-day" }, stamp) : null);
    });
    fill(
      card,
      h(
        "div",
        { class: "card-head" },
        h("h2", { id: "activity-heading" }, "Activity", days.length ? h("span", { class: "help" }, `Peak of ${unit(peak)}`) : null),
        h(
          "div",
          { class: "segmented", role: "group", "aria-label": "What to show" },
          ["count", "minutes"].map((option) =>
            h(
              "button",
              {
                type: "button",
                class: option === mode ? "active" : "",
                "aria-pressed": String(option === mode),
                onClick: () => {
                  mode = option;
                  draw();
                  card.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
                },
              },
              option === "count" ? "Recordings" : "Minutes",
            ),
          ),
        ),
      ),
      days.length ? h("div", { class: "bars", role: "img", "aria-label": `Activity over ${days.length} days` }, bars) : h("p", { class: "muted" }, "No activity in the last 30 days."),
      days.length
        ? h(
            "details",
            {},
            h("summary", {}, "Show as a table"),
            h(
              "table",
              { class: "table" },
              h("thead", {}, h("tr", {}, h("th", {}, "Day"), h("th", {}, "Recordings"), h("th", {}, "Minutes"))),
              h("tbody", {}, days.map((day) => h("tr", {}, h("td", {}, formatDate(`${day.date}T12:00:00`)), h("td", {}, String(day.count || 0)), h("td", {}, ((day.duration || 0) / 60).toFixed(1))))),
            ),
          )
        : null,
    );
  }
  draw();
  return card;
}

function barCard(title, rows, format, empty) {
  const peak = Math.max(1, ...rows.map((row) => row.value));
  return h(
    "section",
    { class: "card" },
    h("h2", {}, title),
    rows.length
      ? h(
          "ul",
          { class: "bar-list" },
          rows.map((row) => {
            const fillNode = h("span", { class: "bar-list-fill" });
            fillNode.style.width = `${(row.value / peak) * 100}%`;
            return h("li", {}, h("span", { class: "bar-list-label" }, row.label), h("span", { class: "bar-list-track" }, fillNode), h("span", { class: "bar-list-value" }, format(row.value)));
          }),
        )
      : h("p", { class: "muted" }, empty),
  );
}

function topWordsCard(words) {
  if (!words.length) return null;
  return h(
    "section",
    { class: "card" },
    h("h2", {}, "Words you use most"),
    h("p", { class: "help" }, "Common small words are left out."),
    h("ul", { class: "chip-row plain" }, words.slice(0, 24).map((word) => h("li", { class: "chip" }, `${word.word} · ${word.count}`))),
  );
}

function storageCard(storage) {
  if (!storage) return null;
  const parts = [
    ["Original audio", storage.raw_audio_bytes],
    ["Converted audio", storage.processed_audio_bytes],
    ["Database", storage.database_bytes],
    ["Backups", storage.backups_bytes],
    ["Models", storage.models_bytes],
  ];
  return h(
    "section",
    { class: "card" },
    h("h2", {}, "Disk space"),
    h("p", { class: "muted" }, `${formatBytes(storage.total_bytes)} used${storage.free_bytes ? ` · ${formatBytes(storage.free_bytes)} free on disk` : ""}`),
    h(
      "ul",
      { class: "bar-list" },
      parts.map(([label, bytes]) => {
        const fillNode = h("span", { class: "bar-list-fill" });
        fillNode.style.width = `${storage.total_bytes ? ((bytes || 0) / storage.total_bytes) * 100 : 0}%`;
        return h("li", {}, h("span", { class: "bar-list-label" }, label), h("span", { class: "bar-list-track" }, fillNode), h("span", { class: "bar-list-value" }, formatBytes(bytes || 0)));
      }),
    ),
    h("p", { class: "help" }, "To free space, delete recordings from History, delete a model in Settings, or remove old backups."),
  );
}
