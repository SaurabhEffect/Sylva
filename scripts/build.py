#!/usr/bin/env python3
"""Build Sylva: the engine as a self-contained folder (PyInstaller), then the desktop app (Tauri).

    python scripts/build.py engine            # dist/sylva-engine/, then start it and talk to it as a check
    python scripts/build.py check             # only the check, on an engine that is already built
    python scripts/build.py check --dev       # the same check on the engine from the source tree
    python scripts/build.py app               # engine + `cargo tauri build` with the engine inside the installer
    python scripts/build.py clean             # remove dist/ and build/

Nothing here downloads a speech model. Models are fetched by the app, and only when the person presses Download.

What you need first (docs/DEPLOYMENT.md has the full steps):
    pip install -e "engine[asr,audio,build]"        for `engine`
    cargo install tauri-cli --version "^2" --locked  for `app`
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = ROOT / "engine"
DIST_DIR = ROOT / "dist"
WORK_DIR = ROOT / "build"
BUNDLE_DIR = DIST_DIR / "sylva-engine"
EXE_NAME = "sylva-engine.exe" if os.name == "nt" else "sylva-engine"
PROTOCOL = 2


class BuildError(RuntimeError):
    """Something went wrong in a way the person running the script can fix; the message says how."""


def log(message: str) -> None:
    print(f"==> {message}", flush=True)


def run(command: list[str], **kwargs) -> None:
    printable = " ".join(f'"{part}"' if " " in part else part for part in command)
    log(f"$ {printable}")
    try:
        subprocess.run(command, check=True, **kwargs)
    except FileNotFoundError as error:
        raise BuildError(f"Could not start {command[0]!r}: {error}") from error
    except subprocess.CalledProcessError as error:
        raise BuildError(f"{command[0]} failed with exit code {error.returncode}.") from error


# ── the check: start the engine the way the app does and talk to it ─────────────────────────────────
class _Process:
    """An engine process with line-by-line reading that cannot hang the script."""

    def __init__(self, command: list[str], data_root: Path, extra_env: dict[str, str] | None = None):
        env = {**os.environ, "SYLVA_DATA_ROOT": str(data_root), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        env.update(extra_env or {})
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=data_root
        )
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.errors: list[str] = []
        threading.Thread(target=self._pump, args=(self.process.stdout, self.lines), daemon=True).start()
        self._stderr_thread = threading.Thread(target=self._collect, daemon=True)
        self._stderr_thread.start()

    @staticmethod
    def _pump(stream, sink: queue.Queue) -> None:
        for raw in iter(stream.readline, b""):
            sink.put(raw.decode("utf-8", "replace").strip())
        sink.put(None)

    def _collect(self) -> None:
        for raw in iter(self.process.stderr.readline, b""):
            self.errors.append(raw.decode("utf-8", "replace").rstrip())
            del self.errors[:-60]

    def read(self, timeout: float) -> dict:
        try:
            line = self.lines.get(timeout=timeout)
        except queue.Empty:
            raise BuildError(f"The engine said nothing for {timeout:.0f} seconds.{self.stderr_tail()}") from None
        if line is None:
            try:  # its output has closed: it is exiting, so wait for the exit code and for the last of its stderr
                code = self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                code = None
            self._stderr_thread.join(timeout=2)
            raise BuildError(f"The engine ended before it answered (exit code {code}).{self.stderr_tail()}")
        try:
            return json.loads(line)
        except ValueError:
            raise BuildError(f"The engine printed something that is not JSON: {line[:200]!r}") from None

    def call(self, command: str, number: int, timeout: float = 30.0, **params) -> dict:
        message = json.dumps({"id": number, "command": command, "params": params})
        self.process.stdin.write(message.encode("ascii") + b"\n")
        self.process.stdin.flush()
        answer = self.read(timeout)
        if answer.get("id") != number or not answer.get("ok"):
            raise BuildError(f"{command} was not answered as expected: {json.dumps(answer)[:300]}")
        return answer["result"]

    def stderr_tail(self) -> str:
        return ("\nWhat the engine printed on stderr:\n  " + "\n  ".join(self.errors[-15:])) if self.errors else ""

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=10)


def make_sample_flac(path: Path) -> bool:
    """Write one second of a tone as a FLAC file with the PyAV of the Python that runs this script (False: cannot)."""
    try:
        import av
        import numpy as np
    except ImportError:
        return False
    rate = 16000
    tone = (6000 * np.sin(2 * np.pi * 220 * np.arange(rate) / rate)).astype("<i2")
    try:
        output = av.open(str(path), "w", format="flac")
        try:
            stream = output.add_stream("flac", rate=rate)
            stream.layout = "mono"
            frame = av.AudioFrame.from_ndarray(tone.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate = rate
            for packet in stream.encode(frame):
                output.mux(packet)
            for packet in stream.encode(None):
                output.mux(packet)
        finally:
            output.close()
    except Exception:  # noqa: BLE001 - a PyAV without a FLAC encoder: the check is skipped, not failed
        path.unlink(missing_ok=True)
        return False
    return True


def check_engine(command: list[str], *, env: dict[str, str] | None = None, timeout: float = 90.0) -> dict:
    """Start the engine on an empty data folder, ask it a few things and shut it down cleanly. Returns a summary."""
    with tempfile.TemporaryDirectory(prefix="sylva-check-") as folder:
        data_root = Path(folder)
        started = time.monotonic()
        engine = _Process(command, data_root, env)
        try:
            ready = engine.read(timeout)
            if ready.get("event") != "ready" or ready.get("protocol") != PROTOCOL:
                raise BuildError(f"The first line was not the expected ready message: {ready}")
            seconds = time.monotonic() - started
            engine.call("ping", 1)
            info = engine.call("get_info", 2)
            if Path(info["data_root"]).resolve() != data_root.resolve():
                raise BuildError(f"The engine ignored SYLVA_DATA_ROOT: it uses {info['data_root']}")
            engine.call("get_settings", 3)
            engine.call("statistics", 4)  # runs real database queries, so a missing schema.sql shows up here
            engine.call("list_models", 5)
            read_flac = None
            sample = data_root / "sample.flac"
            if info.get("capabilities", {}).get("audio_decode") and make_sample_flac(sample):
                # a real compressed file through the real decoder: a missing codec library shows up here
                imported = engine.call("import_audio_path", 6, path=str(sample), process=False)
                length = imported["recording"]["duration_seconds"]
                if abs(length - 1.0) > 0.1:
                    raise BuildError(f"The engine read a 1 second FLAC file as {length} seconds long.")
                read_flac = True
            engine.process.stdin.write(b'{"id": 7, "command": "shutdown"}\n')
            engine.process.stdin.flush()
            engine.process.stdin.close()
            try:
                code = engine.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                raise BuildError("The engine did not exit after `shutdown`.") from None
            if code != 0:
                raise BuildError(f"The engine exited with code {code} instead of 0.{engine.stderr_tail()}")
            return {
                "version": info["version"],
                "protocol": info["protocol"],
                "start_seconds": round(seconds, 2),
                "memory_mb": info.get("memory", {}).get("rss_mb"),
                "capabilities": info.get("capabilities", {}),
                "read_flac": read_flac,
            }
        finally:
            engine.close()


def self_check(command: list[str], env: dict[str, str] | None = None) -> dict:
    """Run `<engine> --self-check` and return its JSON report (the exit code is 1 if a component is broken)."""
    result = subprocess.run(
        command + ["--self-check"],
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {}), "PYTHONIOENCODING": "utf-8"},
        timeout=180,
        check=False,
    )
    try:
        return json.loads(result.stdout)["components"]
    except (ValueError, KeyError):
        raise BuildError(
            f"`--self-check` printed something unexpected (exit code {result.returncode}):\n{result.stdout}{result.stderr}"
        ) from None


def compare_components(expected: dict, built: dict, *, with_llm: bool = False) -> list[str]:
    """What loads from the source tree but not from the bundle (the usual packaging mistake: a missing library)."""
    problems = []
    for name, entry in expected.items():
        if entry.get("ok") is not True or (name == "llama-cpp-python" and not with_llm):
            continue
        got = built.get(name, {})
        if got.get("ok") is not True:
            problems.append(
                f"{name} works from the source tree but not in the build: {got.get('error', 'not included')}"
            )
    return problems


def folder_size_mb(folder: Path) -> float:
    """Space the files in a folder take up. Links add nothing and a file with two names is counted once."""
    seen: set[tuple[int, int]] = set()
    total = 0
    for path in folder.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        info = path.stat()
        if info.st_ino:
            key = (info.st_dev, info.st_ino)
            if key in seen:
                continue
            seen.add(key)
        total += info.st_size
    return total / (1024 * 1024)


def drop_duplicate_links(bundle: Path) -> int:
    """Remove the links PyInstaller makes on Linux from `_internal/libX.so` to `_internal/<package>.libs/libX.so`.

    The links only save disk space, and the engine finds each library through the package folder anyway. The
    installer builders follow links and store every one as a second full copy (about 200 MB), so they go.
    """
    removed = 0
    top = bundle / "_internal"
    if not top.is_dir():
        return removed
    root = bundle.resolve()
    for path in sorted(top.iterdir()):
        if not path.is_symlink():
            continue
        target = path.resolve()
        if target.is_file() and root in target.parents and target.parent.name.endswith(".libs"):
            path.unlink()
            removed += 1
    return removed


# ── the steps ──────────────────────────────────────────────────────────────────────────────────────
def build_engine(*, with_llm: bool = False) -> Path:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        raise BuildError('PyInstaller is not installed. Run:  pip install -e "engine[asr,audio,build]"') from None
    env = dict(os.environ)
    if with_llm:
        env["SYLVA_BUNDLE_LLM"] = "1"
    run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(DIST_DIR),
            "--workpath",
            str(WORK_DIR),
            str(ENGINE_DIR / "sylva_sidecar.spec"),
        ],
        cwd=ROOT,
        env=env,
    )
    exe = BUNDLE_DIR / EXE_NAME
    if not exe.is_file():
        raise BuildError(f"PyInstaller finished but {exe} does not exist.")
    if sys.platform.startswith("linux"):
        removed = drop_duplicate_links(BUNDLE_DIR)
        if removed:
            log(f"Removed {removed} library links that an installer would turn into second copies")
    log(f"Built {BUNDLE_DIR} ({folder_size_mb(BUNDLE_DIR):.0f} MB)")
    return exe


def check_built_engine() -> None:
    exe = BUNDLE_DIR / EXE_NAME
    if not exe.is_file():
        raise BuildError(f"{exe} does not exist. Build it first:  python scripts/build.py engine")
    report = check_engine([str(exe)])
    log("The built engine starts and answers: " + json.dumps(report))
    path = os.pathsep.join(filter(None, [str(ENGINE_DIR), os.environ.get("PYTHONPATH")]))
    expected = self_check([sys.executable, "-m", "engine"], {"PYTHONPATH": path})
    problems = compare_components(expected, self_check([str(exe)]), with_llm=os.environ.get("SYLVA_BUNDLE_LLM") == "1")
    if problems:
        raise BuildError("The build is incomplete:\n  " + "\n  ".join(problems))
    working = sorted(name for name, entry in expected.items() if entry.get("ok") is True)
    log("Every optional component that works from the source tree also loads from the build: " + ", ".join(working))
    if not report["capabilities"].get("transcription"):
        log("Note: this build cannot transcribe (faster-whisper was not installed when it was built).")


def check_dev_engine() -> None:
    path = os.pathsep.join(filter(None, [str(ENGINE_DIR), os.environ.get("PYTHONPATH")]))
    report = check_engine([sys.executable, "-m", "engine"], env={"PYTHONPATH": path})
    log("The engine from the source tree starts and answers: " + json.dumps(report))


def build_app(bundles: list[str] | None, *, with_llm: bool = False) -> None:
    if shutil.which("cargo") is None:
        raise BuildError("Rust is not installed. Get it from https://rustup.rs")
    probe = subprocess.run(["cargo", "tauri", "--version"], capture_output=True, text=True, check=False)
    if probe.returncode != 0:
        raise BuildError('The Tauri command line is missing. Run:  cargo install tauri-cli --version "^2" --locked')
    build_engine(with_llm=with_llm)
    check_built_engine()
    command = ["cargo", "tauri", "build", "--config", "tauri.sidecar.conf.json"]
    if bundles:
        command += ["--bundles", *bundles]
    run(command, cwd=ROOT / "src-tauri")
    target = Path(os.environ.get("CARGO_TARGET_DIR") or ROOT / "src-tauri" / "target")
    log(f"The installer is in {target / 'release' / 'bundle'}")


def clean() -> None:
    for folder in (DIST_DIR, WORK_DIR):
        if folder.exists():
            shutil.rmtree(folder)
            log(f"Removed {folder}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build Sylva.", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__
    )
    commands = parser.add_subparsers(dest="command", required=True)

    engine = commands.add_parser("engine", help="build dist/sylva-engine/ with PyInstaller and check it")
    engine.add_argument("--with-llm", action="store_true", help="also bundle llama.cpp (large; weak at Hindi)")

    check = commands.add_parser("check", help="start the engine and talk to it")
    check.add_argument("--dev", action="store_true", help="check the engine in the source tree instead of dist/")

    app = commands.add_parser("app", help="build the engine and the installer")
    app.add_argument(
        "--bundles", nargs="+", metavar="KIND", help="only these installer kinds, e.g. deb appimage msi nsis dmg"
    )
    app.add_argument("--with-llm", action="store_true", help="also bundle llama.cpp (large; weak at Hindi)")

    commands.add_parser("clean", help="remove dist/ and build/")

    args = parser.parse_args(argv)
    try:
        if args.command == "engine":
            build_engine(with_llm=args.with_llm)
            check_built_engine()
        elif args.command == "check":
            check_dev_engine() if args.dev else check_built_engine()
        elif args.command == "app":
            build_app(args.bundles, with_llm=args.with_llm)
        else:
            clean()
    except BuildError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
