"""A test engine for the Rust bridge that can simulate delays, crashes, noise, and large replies."""

import json
import os
import sys
import threading
import time

write_lock = threading.Lock()


def send(message):
    line = json.dumps(message, ensure_ascii=True)
    with write_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def log(text):
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def handle(request):
    command = request.get("command")
    params = request.get("params") or {}
    identifier = request.get("id")
    if command == "echo":
        send({"id": identifier, "ok": True, "result": params})
    elif command == "ping":
        send({"id": identifier, "ok": True, "result": {"status": "pong", "pid": os.getpid()}})
    elif command == "sleep":
        time.sleep(float(params.get("seconds", 1)))
        send({"id": identifier, "ok": True, "result": {"slept": params.get("seconds", 1)}})
    elif command == "hang":
        threading.Event().wait()
    elif command == "crash":
        log("about to crash")
        os._exit(3)
    elif command == "fail":
        send({"id": identifier, "ok": False, "error": "nope", "error_code": "NOT_FOUND", "details": {"x": 1}})
    elif command == "fail_bare":
        send({"id": identifier, "ok": False, "error": "bare failure"})
    elif command == "noise":
        sys.stdout.write("this is not json\n")
        sys.stdout.write(json.dumps({"event": "something", "id": None}) + "\n")
        sys.stdout.write(json.dumps({"id": 987654, "ok": True, "result": "for nobody"}) + "\n")
        sys.stdout.flush()
        send({"id": identifier, "ok": True, "result": "after the noise"})
    elif command == "big":
        send({"id": identifier, "ok": True, "result": {"text": "x" * int(params.get("kb", 1)) * 1024}})
    elif command == "spam":
        for number in range(int(params.get("lines", 1000))):
            log(f"spam line {number}")
        send({"id": identifier, "ok": True, "result": {"lines": int(params.get("lines", 1000))}})
    elif command == "unicode":
        send({"id": identifier, "ok": True, "result": {"text": "हिन्दी 🎧 नमस्ते"}})
    elif command == "shutdown":
        send({"id": identifier, "ok": True, "result": {"stopping": True}})
        log("shutting down on request")
        os._exit(0)
    else:
        send({"id": identifier, "ok": False, "error": "unknown command", "error_code": "UNKNOWN_COMMAND"})


def main():
    if os.environ.get("FAKE_DIE_BEFORE_READY"):
        log("cannot start: something is missing")
        sys.exit(5)
    delay = float(os.environ.get("FAKE_START_DELAY", "0"))
    if delay:
        time.sleep(delay)
    if os.environ.get("FAKE_NEVER_READY"):
        log("starting, but never going to be ready")
        threading.Event().wait()
    log("fake engine started")
    send({"event": "ready", "version": "0.2.0", "protocol": 2, "pid": os.getpid()})
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw)
        except ValueError:
            continue
        threading.Thread(target=handle, args=(request,), daemon=True).start()
    log("stdin closed, leaving")


if __name__ == "__main__":
    main()
