// App startup, navigation, engine status, and global shortcuts.

import { engine, engineRestart, engineStatus, isEngineProblem, onEngineHealthy, onEngineProblem } from "./api.js";
import { button, clear, fill, focusHeading, h, icon, loading, notice, toast } from "./ui.js";
import { parseHash } from "./util.js";

const NAV = [
  { page: "record", label: "Record", icon: "mic" },
  { page: "history", label: "History", icon: "history" },
  { page: "search", label: "Search", icon: "search" },
  { page: "stats", label: "Statistics", icon: "chart" },
  { page: "settings", label: "Settings", icon: "settings" },
];

const PAGES = {
  record: () => import("./pages/record.js"),
  history: () => import("./pages/history.js"),
  recording: () => import("./pages/viewer.js"),
  search: () => import("./pages/search.js"),
  stats: () => import("./pages/stats.js"),
  settings: () => import("./pages/settings.js"),
};

const main = document.getElementById("main");
const nav = document.getElementById("nav");
const bannerSlot = document.getElementById("banner-slot");

let token = 0;
let cleanup = null;

function buildNav() {
  clear(nav);
  nav.append(
    ...NAV.map((item) =>
      h("a", {
        href: `#/${item.page}`, class: "nav-link", dataset: { page: item.page },
        "aria-keyshortcuts": item.page === "search" ? "/" : null,
      }, icon(item.icon, 19), h("span", {}, item.label)),
    ),
  );
}

function markCurrent(page) {
  const section = page === "recording" ? "history" : page;
  for (const link of nav.querySelectorAll("a")) {
    const current = link.dataset.page === section;
    link.classList.toggle("active", current);
    if (current) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

async function route() {
  const { page, parts, query } = parseHash();
  const name = PAGES[page] ? page : "record";
  const mine = ++token;

  if (cleanup) {
    try {
      cleanup();
    } catch (error) {
      console.error("page cleanup failed", error);
    }
    cleanup = null;
  }
  markCurrent(name);
  const root = h("div", { class: "page", dataset: { page: name } }, loading());
  fill(main, root);
  window.scrollTo(0, 0);

  try {
    const module = await PAGES[name]();
    if (mine !== token) return;
    const context = {
      parts,
      query,
      alive: () => mine === token,
      navigate: (hash) => {
        location.hash = hash;
      },
      rerender: () => route(),
    };
    clear(root);
    const result = await module.mount(root, context);
    if (mine !== token) {
      if (typeof result === "function") result();
      return;
    }
    cleanup = typeof result === "function" ? result : null;
    document.title = `${titleOf(name)} · Sylva`;
    focusHeading(root);
  } catch (error) {
    if (mine !== token) return;
    console.error(error);
    fill(root, notice("error", "This page could not be shown", error?.message || String(error), [button("Try again", { icon: "refresh", onClick: route })]));
  }
}

function titleOf(name) {
  return NAV.find((item) => item.page === name)?.label || (name === "recording" ? "Transcript" : "Sylva");
}

function showBanner(node) {
  fill(bannerSlot, node);
}

function hideBanner() {
  clear(bannerSlot);
}

const PROBLEM_TITLES = {
  NO_SHELL: "Not running inside the Sylva app",
  ENGINE_UNAVAILABLE: "Sylva's engine is not running",
  TIMEOUT: "The engine is not answering",
};

function showProblem(error) {
  const details = error.details || {};
  const technical = [];
  if (Array.isArray(details.searched) && details.searched.length) {
    technical.push("Looked for the engine here:", ...details.searched, "");
  }
  if (Array.isArray(details.stderr_tail) && details.stderr_tail.length) {
    technical.push("What the engine last said:", ...details.stderr_tail);
  }
  const body = h(
    "div",
    {},
    h("p", {}, error.message),
    technical.length ? h("details", {}, h("summary", {}, "Technical details"), h("pre", { class: "log" }, technical.join("\n"))) : null,
  );
  const actions = error.code === "NO_SHELL" ? [] : [button("Restart engine", { variant: "primary", icon: "refresh", onClick: restart })];
  showBanner(notice("error", PROBLEM_TITLES[error.code] || "Something is wrong with the engine", body, actions));
}

async function restart(event) {
  const trigger = event?.currentTarget;
  if (trigger) trigger.disabled = true;
  showBanner(notice("info", "Restarting the engine…", "This can take a few seconds."));
  try {
    await engineRestart();
    await engine("ping");
    hideBanner();
    toast("The engine is running again.", "ok");
    route();
  } catch (error) {
    if (!isEngineProblem(error)) showBanner(notice("error", "The engine could not be restarted", error.message));
  }
}

async function watchEngineAtStart() {
  try {
    const status = await engineStatus();
    if (!status.running) {
      showBanner(notice("info", "Starting the engine…", "The first start can take a few seconds."));
    }
    await engine("ping");
    hideBanner();
  } catch (error) {
    if (!isEngineProblem(error)) console.error(error);
  }
}

function typingInField(target) {
  return target instanceof HTMLElement && (target.isContentEditable || ["INPUT", "SELECT", "TEXTAREA"].includes(target.tagName));
}

window.addEventListener("keydown", (event) => {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.key === "/" && !typingInField(event.target)) {
    event.preventDefault();
    if (parseHash().page === "search") document.getElementById("search-input")?.focus();
    else location.hash = "#/search";
  }
});

for (const name of ["dragover", "drop"]) window.addEventListener(name, (event) => event.preventDefault());

onEngineProblem(showProblem);
onEngineHealthy(hideBanner);
document.querySelector(".skip-link").addEventListener("click", (event) => {
  event.preventDefault();
  main.focus();
});
window.addEventListener("hashchange", route);
buildNav();
route();
watchEngineAtStart();
