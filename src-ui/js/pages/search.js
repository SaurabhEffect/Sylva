// Search transcripts as the query changes.

import { engine, messageOf } from "../api.js";
import { button, emptyState, fill, h, icon, loading, notice } from "../ui.js";
import { debounce, formatDate, formatDuration, hashFor, languageName, plural, snippetPieces } from "../util.js";

const PAGE_SIZE = 30;
const TIER_ORDER = ["clean", "raw", "rephrased"];
const TIER_LABELS = { raw: "Raw", clean: "Clean", rephrased: "Rephrased" };
const remembered = { query: "", tier: "", tag: "", from: "", to: "" };

export async function mount(root, ctx) {
  let token = 0;
  let items = [];
  let hasMore = false;
  const input = h("input", {
    id: "search-input",
    name: "query",
    maxlength: "500",
    type: "search",
    class: "search-input",
    placeholder: "Search your transcripts…",
    autocomplete: "off",
    spellcheck: "false",
    "aria-label": "Search your transcripts",
    value: remembered.query,
  });
  const tierSelect = h(
    "select",
    { name: "tier", "aria-label": "Transcript version" },
    h("option", { value: "" }, "Any version"),
    ...TIER_ORDER.map((tier) => h("option", { value: tier, selected: remembered.tier === tier }, TIER_LABELS[tier])),
  );
  const tagSelect = h("select", { name: "tag", "aria-label": "Tag" }, h("option", { value: "" }, "Any tag"));
  const fromInput = h("input", { type: "date", name: "from", "aria-label": "From date", value: remembered.from });
  const toInput = h("input", { type: "date", name: "to", "aria-label": "To date", value: remembered.to });
  const summary = h("p", { class: "muted search-summary", role: "status" });
  const results = h("div", { class: "results" });
  const more = h("div", { class: "row center" });

  fill(
    root,
    h("header", { class: "page-head" }, h("h1", {}, "Search")),
    h(
      "div",
      { role: "search" },
      h("div", { class: "search-box" }, icon("search", 19), input),
      h("div", { class: "filters" }, tierSelect, tagSelect, h("label", { class: "inline" }, "From", fromInput), h("label", { class: "inline" }, "To", toInput)),
    ),
    summary,
    results,
    more,
  );

  const tags = await engine("list_tags").catch(() => []);
  if (!ctx.alive()) return undefined;
  for (const tag of Array.isArray(tags) ? tags : []) {
    tagSelect.append(h("option", { value: tag.name, selected: tag.name === remembered.tag }, `${tag.name} (${tag.count})`));
  }

  function payload(offset) {
    const body = { query: input.value.trim(), limit: PAGE_SIZE, offset };
    if (tierSelect.value) body.tier = tierSelect.value;
    if (tagSelect.value) body.tag = tagSelect.value;
    if (fromInput.value) body.date_from = fromInput.value;
    if (toInput.value) body.date_to = toInput.value;
    return body;
  }

  function remember() {
    Object.assign(remembered, { query: input.value, tier: tierSelect.value, tag: tagSelect.value, from: fromInput.value, to: toInput.value });
  }

  async function run(append = false) {
    remember();
    const query = input.value.trim();
    if (!query) {
      token += 1;
      items = [];
      summary.textContent = "";
      fill(more);
      fill(results, emptyState("Search your recordings", "Try a word like “meet” to find “meeting”, or put a phrase in quotes for an exact match."));
      return;
    }
    const mine = ++token;
    if (!append) fill(results, loading("Searching…"));
    try {
      const page = await engine("search", payload(append ? items.length : 0));
      if (mine !== token || !ctx.alive()) return; // a newer search has started
      items = append ? items.concat(page.items) : page.items;
      hasMore = Boolean(page.has_more);
      draw();
    } catch (error) {
      if (mine !== token || !ctx.alive()) return;
      fill(results, notice("error", "The search did not work", messageOf(error), [button("Try again", { icon: "refresh", onClick: () => run(false) })]));
      fill(more);
      summary.textContent = "";
    }
  }

  function groups() {
    const byRecording = new Map();
    for (const item of items) {
      if (!byRecording.has(item.recording_id)) byRecording.set(item.recording_id, []);
      byRecording.get(item.recording_id).push(item);
    }
    return [...byRecording.values()].map((hits) => hits.slice().sort((a, b) => TIER_ORDER.indexOf(a.tier) - TIER_ORDER.indexOf(b.tier)));
  }

  function draw() {
    const found = groups();
    if (!found.length) {
      summary.textContent = "";
      fill(results, emptyState("No matches", "Try fewer words, or the beginning of a word. Hindi can be typed in Devanagari."));
      fill(more);
      return;
    }
    summary.textContent = `${plural(found.length, "recording")} found${hasMore ? " so far" : ""}`;
    fill(
      results,
      found.map((hits) => {
        const best = hits[0];
        return h(
          "article",
          { class: "result" },
          h(
            "a",
            { class: "result-main", href: hashFor("recording", best.recording_id, { tier: best.tier }) },
            h("p", { class: "snippet" }, snippetPieces(best.snippet).map((piece) => (piece.mark ? h("mark", {}, piece.text) : piece.text))),
            h("p", { class: "muted" }, [formatDate(best.created_at), formatDuration(best.duration_seconds), languageName(best.language)].filter(Boolean).join(" · ")),
          ),
          h(
            "div",
            { class: "chip-row" },
            hits.map((hit) => h("a", { class: "chip chip-filter", href: hashFor("recording", hit.recording_id, { tier: hit.tier }), title: `Open the ${TIER_LABELS[hit.tier] || hit.tier} version` }, TIER_LABELS[hit.tier] || hit.tier)),
          ),
        );
      }),
    );
    fill(more, hasMore ? button("Show more results", { onClick: () => run(true) }) : null);
  }

  const soon = debounce(() => run(false), 250);
  input.addEventListener("input", soon);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") soon.flush();
  });
  for (const control of [tierSelect, tagSelect, fromInput, toInput]) control.addEventListener("change", () => run(false));

  await run(false);
  input.focus();
  return () => {
    soon.cancel();
    token += 1;
  };
}
