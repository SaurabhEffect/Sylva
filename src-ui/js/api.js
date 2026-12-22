// Centralize shell calls and normalize engine errors.

export class EngineError extends Error {
  constructor(code, message, details = {}) {
    super(message);
    this.name = "EngineError";
    this.code = code;
    this.details = details && typeof details === "object" ? details : {};
  }
}

const ENGINE_PROBLEMS = new Set(["ENGINE_UNAVAILABLE", "TIMEOUT", "NO_SHELL"]);
export const isEngineProblem = (error) => error instanceof EngineError && ENGINE_PROBLEMS.has(error.code);

export function normalizeError(raw) {
  if (raw instanceof EngineError) return raw;
  if (raw && typeof raw === "object" && typeof raw.code === "string") {
    return new EngineError(raw.code, String(raw.message || "Something went wrong."), raw.details);
  }
  if (typeof raw === "string") return new EngineError("UNKNOWN", raw);
  if (raw instanceof Error) return new EngineError("UNKNOWN", raw.message);
  return new EngineError("UNKNOWN", "Something went wrong.");
}

const listeners = { problem: new Set(), healthy: new Set() };
export function onEngineProblem(fn) {
  listeners.problem.add(fn);
  return () => listeners.problem.delete(fn);
}

export function onEngineHealthy(fn) {
  listeners.healthy.add(fn);
  return () => listeners.healthy.delete(fn);
}

function core() {
  return window.__TAURI__?.core ?? null;
}

const NO_SHELL = new EngineError(
  "NO_SHELL",
  "This page is not running inside the Sylva app, so there is no engine to talk to. Start the app with `cargo tauri dev` or open the installed program.",
);

let healthy = null;

export async function engine(command, payload = {}) {
  const shell = core();
  if (!shell?.invoke) {
    listeners.problem.forEach((fn) => fn(NO_SHELL));
    throw NO_SHELL;
  }
  try {
    const result = await shell.invoke("engine_command", { command, payload });
    if (healthy !== true) {
      healthy = true;
      listeners.healthy.forEach((fn) => fn());
    }
    return result;
  } catch (raw) {
    const error = normalizeError(raw);
    if (isEngineProblem(error)) {
      healthy = false;
      listeners.problem.forEach((fn) => fn(error));
    } else if (healthy !== true) {
      // The engine answered (with a refusal), so it is running.
      healthy = true;
      listeners.healthy.forEach((fn) => fn());
    }
    throw error;
  }
}

export async function engineStatus() {
  const shell = core();
  if (!shell?.invoke) throw NO_SHELL;
  try {
    return await shell.invoke("engine_status");
  } catch (raw) {
    throw normalizeError(raw);
  }
}

export async function engineRestart() {
  const shell = core();
  if (!shell?.invoke) throw NO_SHELL;
  try {
    const status = await shell.invoke("engine_restart");
    healthy = null;
    return status;
  } catch (raw) {
    throw normalizeError(raw);
  }
}

export function audioUrl(path) {
  const shell = core();
  if (!path || !shell?.convertFileSrc) return "";
  return shell.convertFileSrc(path);
}

export function messageOf(error) {
  return normalizeError(error).message;
}
