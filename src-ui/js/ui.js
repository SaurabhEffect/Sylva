// DOM helpers render text as text, never as injected markup.

const SVG_NS = "http://www.w3.org/2000/svg";
const PROPERTIES = new Set(["value", "checked", "disabled", "selected", "hidden", "indeterminate", "open"]);

function append(parent, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false || child === true) continue;
    if (Array.isArray(child)) append(parent, child);
    else if (child instanceof Node) parent.append(child);
    else parent.append(document.createTextNode(String(child)));
  }
}

export function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props ?? {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2).toLowerCase(), value);
    else if (PROPERTIES.has(key)) node[key] = value;
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  append(node, children);
  return node;
}

export function clear(node) {
  node.replaceChildren();
  return node;
}

export function fill(node, ...children) {
  node.replaceChildren();
  append(node, children);
  return node;
}

const circle = (x, y, r) => `M${x - r} ${y}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0-${2 * r} 0`;
const ICONS = {
  mic: ["M12 3a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z", "M5.5 11a6.5 6.5 0 0 0 13 0", "M12 17.5V21", "M9 21h6"],
  history: [circle(12, 12, 9), "M12 7v5l3.5 2"],
  search: [circle(11, 11, 7), "M16.2 16.2L21 21"],
  chart: ["M5 20v-7", "M12 20V5", "M19 20v-10"],
  settings: [
    "M4 6h9",
    "M17 6h3",
    circle(15, 6, 2),
    "M4 12h3",
    "M11 12h9",
    circle(9, 12, 2),
    "M4 18h11",
    "M19 18h1",
    circle(17, 18, 2),
  ],
  play: ["M7.5 4.8v14.4L19 12z"],
  pause: ["M8 5v14", "M16 5v14"],
  stop: ["M7 7h10v10H7z"],
  upload: ["M12 15V4", "M7.5 8.5L12 4l4.5 4.5", "M5 19.5h14"],
  download: ["M12 4v11", "M7.5 10.5L12 15l4.5-4.5", "M5 19.5h14"],
  trash: ["M4 7h16", "M10 11v6", "M14 11v6", "M6 7l1 13h10l1-13", "M9 7V4h6v3"],
  tag: ["M3 12.5V4h8.5l9 9-8.5 8.5z", "M7.5 8v.01"],
  refresh: ["M20 12a8 8 0 1 1-2.5-5.8", "M20 4v5h-5"],
  x: ["M6 6l12 12", "M18 6L6 18"],
  check: ["M5 12.5l4.5 4.5L19 7.5"],
  alert: ["M12 4l9.5 16.5h-19z", "M12 10v4.5", "M12 17.5v.01"],
  info: [circle(12, 12, 9), "M12 11v5", "M12 8v.01"],
  copy: ["M9 9h11v11H9z", "M5 15V4h10"],
  back: ["M19 12H5", "M11 6l-6 6 6 6"],
  more: [circle(5, 12, 1), circle(12, 12, 1), circle(19, 12, 1)],
};

const FILLED = new Set(["play", "stop"]);

export function icon(name, size = 18) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  svg.setAttribute("class", `icon icon-${name}`);
  const filled = FILLED.has(name);
  svg.setAttribute("fill", filled ? "currentColor" : "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", filled ? "1.5" : "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  for (const d of ICONS[name] ?? []) {
    const path = document.createElementNS(SVG_NS, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

export function button(label, { variant = "", icon: iconName, onClick, title, disabled, type = "button", ...rest } = {}) {
  const classes = ["btn", variant && `btn-${variant}`].filter(Boolean).join(" ");
  return h(
    "button",
    { class: classes, type, onClick, title, disabled, ...rest },
    iconName ? icon(iconName, 16) : null,
    label ? h("span", {}, label) : null,
  );
}

export function iconButton(iconName, label, { onClick, variant = "quiet", ...rest } = {}) {
  return h("button", { class: `btn btn-icon btn-${variant}`, type: "button", "aria-label": label, title: label, onClick, ...rest }, icon(iconName, 18));
}

export function chip(text, kind = "") {
  return h("span", { class: `chip ${kind ? `chip-${kind}` : ""}` }, text);
}

export function spinner(label) {
  return h("span", { class: "spinner", role: "status", "aria-label": label || "Loading" });
}

export function loading(text = "Loading…") {
  return h("p", { class: "loading" }, spinner(text), h("span", {}, text));
}

export function emptyState(title, text, ...actions) {
  return h(
    "div",
    { class: "empty" },
    h("h2", {}, title),
    text ? h("p", {}, text) : null,
    actions.length ? h("div", { class: "row" }, actions) : null,
  );
}

export function notice(kind, title, body, actions) {
  const role = kind === "error" ? "alert" : "status";
  return h(
    "div",
    { class: `notice notice-${kind}`, role },
    icon(kind === "ok" ? "check" : kind === "info" ? "info" : "alert", 20),
    h(
      "div",
      { class: "notice-body" },
      title ? h("strong", {}, title) : null,
      body ? (typeof body === "string" ? h("p", {}, body) : body) : null,
      actions?.length ? h("div", { class: "row" }, actions) : null,
    ),
  );
}

export function progressBar(value, label = "Progress") {
  const bar = h("div", { class: "progress", role: "progressbar", "aria-label": label, "aria-valuemin": "0", "aria-valuemax": "100" }, h("div", { class: "progress-fill" }));
  setProgress(bar, value);
  return bar;
}

export function setProgress(bar, value) {
  const fillNode = bar.firstElementChild;
  if (value === null || value === undefined || Number.isNaN(value)) {
    bar.classList.add("indeterminate");
    bar.removeAttribute("aria-valuenow");
    fillNode.style.width = "";
    return;
  }
  const percent = Math.round(Math.min(1, Math.max(0, value)) * 100);
  bar.classList.remove("indeterminate");
  bar.setAttribute("aria-valuenow", String(percent));
  fillNode.style.width = `${percent}%`;
}

export function toast(message, kind = "info", ms = 4500) {
  const host = document.getElementById("toasts");
  if (!host) return;
  const node = h("div", { class: `toast toast-${kind}` }, icon(kind === "error" ? "alert" : kind === "ok" ? "check" : "info", 18), h("span", {}, message));
  host.append(node);
  while (host.children.length > 4) host.firstElementChild.remove();
  setTimeout(() => node.remove(), kind === "error" ? Math.max(ms, 8000) : ms);
}

export function confirmDialog({ title, message, confirmLabel = "Confirm", cancelLabel = "Cancel", danger = false }) {
  if (typeof HTMLDialogElement === "undefined") {
    return Promise.resolve(window.confirm(`${title}\n\n${message}`));
  }
  return new Promise((resolve) => {
    const confirmButton = button(confirmLabel, { variant: danger ? "danger" : "primary", onClick: () => dialog.close("yes") });
    const cancelButton = button(cancelLabel, { onClick: () => dialog.close("no") });
    const dialog = h(
      "dialog",
      { class: "dialog", "aria-labelledby": "dialog-title" },
      h("h2", { id: "dialog-title" }, title),
      h("p", {}, message),
      h("div", { class: "row end" }, cancelButton, confirmButton),
    );
    dialog.addEventListener("close", () => {
      resolve(dialog.returnValue === "yes");
      dialog.remove();
    });
    document.body.append(dialog);
    dialog.showModal();
    cancelButton.focus();
  });
}

let fieldCounter = 0;

export function field(label, control, help) {
  fieldCounter += 1;
  const id = control.id || `field-${fieldCounter}`;
  control.id = id;
  const helpId = help ? `${id}-help` : null;
  if (helpId) control.setAttribute("aria-describedby", helpId);
  const wrapper = h(
    "div",
    { class: "field" },
    h("label", { for: id }, label),
    control,
    help ? h("p", { class: "help", id: helpId }, help) : null,
  );
  wrapper.control = control;
  return wrapper;
}

export function toggle(label, checked, onChange, help) {
  fieldCounter += 1;
  const id = `toggle-${fieldCounter}`;
  const helpId = help ? `${id}-help` : null;
  const input = h("input", {
    type: "checkbox",
    id,
    checked: Boolean(checked),
    role: "switch",
    "aria-describedby": helpId,
    onChange: (event) => onChange(event.target.checked, event.target),
  });
  const wrapper = h(
    "div",
    { class: "toggle" },
    input,
    h("div", { class: "toggle-text" }, h("label", { class: "toggle-label", for: id }, label), help ? h("span", { class: "help", id: helpId }, help) : null),
  );
  wrapper.control = input;
  return wrapper;
}

export function focusHeading(root) {
  if (document.activeElement && document.activeElement !== document.body && root.contains(document.activeElement)) return;
  const heading = root.querySelector("h1");
  if (heading) {
    heading.setAttribute("tabindex", "-1");
    heading.focus({ preventScroll: true });
  }
}
