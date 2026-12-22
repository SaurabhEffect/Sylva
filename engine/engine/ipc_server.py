"""Newline-delimited JSON server for the app and command-line engine."""

from __future__ import annotations

import base64
import binascii
import copy
import json
import logging
import logging.handlers
import math
import os
import platform
import queue
import shutil
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from engine import PROTOCOL_VERSION, __version__, deps
from engine.asr.engine import ASREngine
from engine.audio.capture import AudioCapture, recover_orphans
from engine.audio.preprocess import SUPPORTED_EXTENSIONS
from engine.config import (
    COMPUTE_TYPES,
    DEVICES,
    LEGACY_KEYS,
    MODEL_SIZES,
    Config,
    default_data_root,
    validate_setting,
)
from engine.errors import (
    SylvaError,
    SylvaErrorCode,
    free_space_mb,
    invalid,
    not_found,
    translate_exception,
)
from engine.jobs import Job, JobManager
from engine.memory_saver import (
    apply_first_run_defaults,
    get_memory_info,
    plan_runtime,
    release_memory,
)
from engine.models import ASR_MODELS, LLM_MODELS, ModelManager
from engine.pipeline.orchestrator import Orchestrator
from engine.rephrase.llm_runner import LocalRephraser
from engine.storage.db import TIERS, Database
from engine.storage.files import (
    backup_database,
    backup_full,
    find_backup,
    list_backups,
    remove_audio_files,
    resolve_audio_path,
    restore_audio,
    storage_stats,
    validate_backup,
)
from engine.storage.search import search_transcripts

logger = logging.getLogger("engine.ipc")
LANGUAGES = [
    {"code": "", "label": "Auto-detect"},
    {"code": "en", "label": "English"},
    {"code": "hi", "label": "Hindi"},
    {"code": "bn", "label": "Bengali"},
    {"code": "gu", "label": "Gujarati"},
    {"code": "kn", "label": "Kannada"},
    {"code": "ml", "label": "Malayalam"},
    {"code": "mr", "label": "Marathi"},
    {"code": "pa", "label": "Punjabi"},
    {"code": "ta", "label": "Tamil"},
    {"code": "te", "label": "Telugu"},
    {"code": "ur", "label": "Urdu"},
    {"code": "ne", "label": "Nepali"},
    {"code": "es", "label": "Spanish"},
    {"code": "fr", "label": "French"},
    {"code": "de", "label": "German"},
    {"code": "pt", "label": "Portuguese"},
    {"code": "ar", "label": "Arabic"},
    {"code": "zh", "label": "Chinese"},
    {"code": "ja", "label": "Japanese"},
]
STATUSES = ("recorded", "queued", "processing", "done", "failed")
UPLOAD_TTL_SECONDS = 3600
MAX_PARALLEL_UPLOADS = 4
MAX_CHUNK_BYTES = 4 * 1024 * 1024
MAX_LINE_BYTES = 8 * 1024 * 1024
_TOO_LONG = object()
IDLE_CHECK_SECONDS = 15


def setup_logging(logs_dir: Path, level: str | None = None) -> None:
    """Log to ``<logs_dir>/engine.log`` (rotating, 2 x 1 MB) and to stderr - never to stdout."""
    root = logging.getLogger()
    if getattr(root, "_sylva_configured", False):
        return
    root.setLevel((level or os.environ.get("SYLVA_LOG_LEVEL") or "INFO").upper())
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(formatter)
    root.addHandler(stream)
    try:
        Path(logs_dir).mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            Path(logs_dir) / "engine.log",
            maxBytes=1_000_000,
            backupCount=1,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError as error:
        root.warning("Cannot write the log file: %s", error)
    root._sylva_configured = True


def _json_safe(value: Any) -> Any:
    """Replace NaN/Infinity (not valid JSON) by ``None``."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def dumps(payload: dict) -> str:
    """One protocol line. Pure ASCII, so the console encoding can never break it."""
    try:
        return json.dumps(
            payload,
            ensure_ascii=True,
            allow_nan=False,
            default=str,
            separators=(",", ":"),
        )
    except ValueError:
        return json.dumps(
            _json_safe(payload),
            ensure_ascii=True,
            allow_nan=False,
            default=str,
            separators=(",", ":"),
        )


class _Upload:
    def __init__(self, upload_id: str, filename: str, path: Path, size: int | None):
        self.id = upload_id
        self.filename = filename
        self.path = path
        self.size = size
        self.received = 0
        self.created = time.monotonic()
        self.handle = open(path, "wb")
        self.lock = threading.Lock()

    def close(self) -> None:
        try:
            self.handle.close()
        except OSError:
            pass


class IPCServer:
    def __init__(
        self,
        data_root: Path | str | None = None,
        models_dir: Path | str | None = None,
        *,
        asr=None,
        rephraser=None,
        capture: AudioCapture | None = None,
    ):
        self.started = time.monotonic()
        self.warnings: list[str] = []
        self.config = Config(Path(data_root) if data_root else default_data_root())
        self.config.ensure_directories()
        self.models = ModelManager(models_dir or self.config.models_dir)
        self._stop = threading.Event()
        self._out: Any = None  # the stream the replies go to; set by serve()
        self._out_lock = threading.Lock()
        self._uploads: dict[str, _Upload] = {}
        self._uploads_lock = threading.Lock()
        self._inflight = 0
        self._inflight_cv = threading.Condition()
        self._closed = False
        self.database, quarantined = Database.open_or_quarantine(
            self.config.database_path
        )
        if quarantined:
            self.warnings.append(quarantined)
        self.config.load_from_db(self.database)
        first = apply_first_run_defaults(self.config, self.database, get_memory_info())
        self.first_run = first is not None
        if first and first.get("changes"):
            logger.info("Low-RAM defaults applied: %s", first["changes"])
        recovered = self.database.recover_interrupted()
        if recovered:
            logger.info("%d interrupted job(s) marked as failed", recovered)
        self._clean_tmp()
        self.capture = capture or AudioCapture(self.config.raw_audio_dir)
        self._recover_orphans()
        self.asr = asr if asr is not None else ASREngine(models=self.models)
        self._configure_asr()
        self.rephraser = rephraser if rephraser is not None else LocalRephraser()
        self.jobs = JobManager()
        self._idle_thread = threading.Thread(
            target=self._idle_loop, name="idle-unload", daemon=True
        )
        self._idle_thread.start()
        self._commands: dict[str, Callable[[dict], Any]] = {
            name[4:]: getattr(self, name)
            for name in dir(self)
            if name.startswith("cmd_")
        }

    def _clean_tmp(self) -> None:
        uploads = self.config.tmp_dir / "uploads"
        if uploads.is_dir():
            shutil.rmtree(uploads, ignore_errors=True)
        uploads.mkdir(parents=True, exist_ok=True)

    def _recover_orphans(self) -> None:
        """Re-attach recordings that were interrupted by a crash or power cut (audio without a database row)."""
        try:
            with self.database.lock:
                known = {
                    row[0]
                    for row in self.database.connection.execute(
                        "SELECT id FROM recordings"
                    )
                }
            for item in recover_orphans(self.config.raw_audio_dir, known):
                self.database.add_recording(
                    {
                        "id": item["id"],
                        "duration_seconds": item["duration_seconds"],
                        "raw_audio_path": item["path"],
                        "sample_rate": 16000,
                        "status": "recorded",
                        "device_info": {"source": "microphone", "recovered": True},
                    }
                )
                self.warnings.append(
                    f"Recovered an interrupted recording ({item['duration_seconds']:.0f} s) after an unexpected shutdown."
                )
                logger.warning("Recovered orphan recording %s", item["id"])
        except Exception:
            logger.exception("Orphan recovery failed")

    def _configure_asr(self, config: Config | None = None) -> None:
        configure = getattr(self.asr, "configure", None)
        if callable(configure):
            configure(config or self.config, self.models)

    def _idle_loop(self) -> None:
        while not self._stop.wait(IDLE_CHECK_SECONDS):
            try:
                seconds = self.config.idle_unload_seconds
                unload = getattr(self.asr, "unload_if_idle", None)
                if seconds > 0 and callable(unload) and not self.jobs.busy:
                    unload(seconds)
            except Exception:  # noqa: BLE001
                logger.exception("idle unload failed")

    def handle_request(self, line: str) -> str:
        """Process one request line and return one response line."""
        try:
            request = json.loads(line)
        except (json.JSONDecodeError, TypeError) as error:
            return dumps(
                {
                    "id": None,
                    "ok": False,
                    "error": f"Not valid JSON: {error}",
                    "error_code": "INVALID_ARGUMENT",
                    "details": {},
                }
            )
        return dumps(self.handle(request))

    def handle(self, request: Any) -> dict:
        if not isinstance(request, dict):
            return {
                "id": None,
                "ok": False,
                "error": "A request must be a JSON object.",
                "error_code": "INVALID_ARGUMENT",
                "details": {},
            }
        request_id = request.get("id")
        command = request.get("command") or request.get("method")
        params = request.get("params")
        if not isinstance(params, dict):
            params = {
                key: value
                for key, value in request.items()
                if key not in ("id", "command", "method", "params", "jsonrpc")
            }
        started = time.monotonic()
        try:
            if not isinstance(command, str) or not command:
                raise invalid("Missing 'command'.", field="command")
            handler = self._commands.get(command)
            if handler is None:
                raise SylvaError(
                    SylvaErrorCode.UNKNOWN_COMMAND,
                    f"Unknown command: {command}",
                    {"command": command},
                )
            result = handler(params)
            return {"id": request_id, "ok": True, "result": result}
        except SylvaError as error:
            if error.code not in (
                SylvaErrorCode.NOT_FOUND,
                SylvaErrorCode.UNKNOWN_COMMAND,
            ):
                logger.warning(
                    "%s failed: [%s] %s", command, error.code.value, error.message
                )
            payload = error.to_dict()
            return {
                "id": request_id,
                **payload,
                "details": payload.get("details") or {},
            }
        except Exception as error:  # noqa: BLE001
            logger.error("%s crashed:\n%s", command, traceback.format_exc())
            translated = translate_exception(
                error, default=SylvaErrorCode.INTERNAL_ERROR
            )
            payload = translated.to_dict()
            return {
                "id": request_id,
                **payload,
                "details": payload.get("details") or {},
            }
        finally:
            elapsed = time.monotonic() - started
            if elapsed > 2:
                logger.info("%s took %.1f s", command, elapsed)

    def _write_line(self, text: str) -> None:
        with self._out_lock:
            try:
                self._out.write(text + "\n")
                self._out.flush()
            except (OSError, ValueError):
                self._stop.set()  # the shell is gone

    def _send(self, payload: dict) -> None:
        self._write_line(dumps(payload))

    def serve(self, stdin=None, stdout=None) -> None:
        """Read requests from ``stdin`` (a binary stream) until it closes or ``shutdown`` arrives."""
        stdin = stdin if stdin is not None else sys.stdin.buffer
        self._out = stdout if stdout is not None else sys.stdout
        lines: queue.Queue[Any] = queue.Queue()

        def read() -> None:
            discarding = False
            try:
                while True:
                    raw = stdin.readline(MAX_LINE_BYTES + 1)
                    if not raw:
                        break
                    newline = b"\n" if isinstance(raw, bytes) else "\n"
                    complete = raw.endswith(newline)
                    if discarding:
                        discarding = not complete
                        continue
                    if len(raw) - (1 if complete else 0) > MAX_LINE_BYTES:
                        discarding = not complete
                        lines.put(_TOO_LONG)
                        continue
                    lines.put(
                        raw.decode("utf-8", "replace")
                        if isinstance(raw, bytes)
                        else raw
                    )
            except (OSError, ValueError):
                pass
            finally:
                lines.put(None)

        threading.Thread(target=read, name="stdin-reader", daemon=True).start()
        self._send(
            {
                "event": "ready",
                "version": __version__,
                "protocol": PROTOCOL_VERSION,
                "pid": os.getpid(),
            }
        )
        pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="rpc")

        def work(text: str) -> None:
            try:
                self._write_line(self.handle_request(text))
            finally:
                with self._inflight_cv:
                    self._inflight -= 1
                    self._inflight_cv.notify_all()

        try:
            while not self._stop.is_set():
                try:
                    line = lines.get(timeout=0.5)
                except queue.Empty:
                    continue
                if line is None:
                    break
                if line is _TOO_LONG:
                    self._write_line(
                        dumps(
                            {
                                "id": None,
                                "ok": False,
                                "error": f"That request is longer than {MAX_LINE_BYTES // (1024 * 1024)} MB and was ignored.",
                                "error_code": "INVALID_ARGUMENT",
                                "details": {"max_bytes": MAX_LINE_BYTES},
                            }
                        )
                    )
                    continue
                line = line.strip()
                if line:
                    with self._inflight_cv:
                        self._inflight += 1
                    pool.submit(work, line)
        finally:
            deadline = time.monotonic() + 3
            with self._inflight_cv:
                while self._inflight > 0 and time.monotonic() < deadline:
                    self._inflight_cv.wait(0.1)
            pool.shutdown(wait=False, cancel_futures=True)
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        try:
            if self.capture.active:
                self.capture.stop()
        except Exception:
            logger.exception("Could not stop the recording on shutdown")
        try:
            self.jobs.shutdown(timeout=8)
        except Exception:
            logger.exception("Could not stop jobs")
        with self._uploads_lock:
            for upload in list(self._uploads.values()):
                upload.close()
            self._uploads.clear()
        unload = getattr(self.asr, "unload", None)
        if callable(unload):
            try:
                unload(blocking=False)
            except TypeError:
                unload()
        try:
            self.database.close()
        except Exception:
            logger.exception("Could not close the database")

    @staticmethod
    def _optional_text(params: dict, key: str, *, maximum: int = 2000) -> str | None:
        value = params.get(key)
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            raise invalid(f"Parameter '{key}' must be text.", field=key)
        if len(value) > maximum:
            raise invalid(f"Parameter '{key}' is too long.", field=key)
        return value

    @classmethod
    def _text(cls, params: dict, key: str, *, maximum: int = 2000) -> str:
        value = cls._optional_text(params, key, maximum=maximum)
        if value is None:
            raise invalid(f"Missing parameter '{key}'.", field=key)
        return value

    @staticmethod
    def _int(params: dict, key: str, default: int, low: int, high: int) -> int:
        value = params.get(key)
        if value is None:
            return default
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise invalid(
                f"Parameter '{key}' must be a whole number.", field=key
            ) from None
        return max(low, min(high, number))

    @staticmethod
    def _flag(params: dict, key: str, default: bool) -> bool:
        value = params.get(key)
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in ("true", "false", "1", "0"):
            return value.lower() in ("true", "1")
        if isinstance(value, int):
            return bool(value)
        raise invalid(f"Parameter '{key}' must be true or false.", field=key)

    def _audio_state(self, rec: dict) -> tuple[Path | None, Path | None]:
        raw = resolve_audio_path(rec.get("raw_audio_path"), self.config.data_root)
        processed = resolve_audio_path(
            rec.get("processed_audio_path"), self.config.data_root
        )
        return raw, processed

    def _summary(self, rec: dict) -> dict:
        raw, processed = self._audio_state(rec)
        job = self.jobs.active_for_recording(rec["id"])
        return {
            "id": rec["id"],
            "created_at": rec.get("created_at"),
            "duration_seconds": rec.get("duration_seconds") or 0.0,
            "status": rec.get("status"),
            "error": rec.get("error"),
            "language": rec.get("language"),
            "sample_rate": rec.get("sample_rate"),
            "source": rec.get("source"),
            "original_name": rec.get("original_name"),
            "preview": rec.get("preview"),
            "tags": rec.get("tags", []),
            "has_audio": bool(raw or processed),
            "job": self.jobs.describe(job) if job else None,
        }

    def _detail(self, rec: dict) -> dict:
        item = self._summary(rec)
        raw, processed = self._audio_state(rec)
        playable = processed or raw
        item.update(
            audio_path=str(playable) if playable else None,
            audio_kind=("processed" if processed else "raw") if playable else None,
            raw_audio_path=str(raw) if raw else None,
            processed_audio_path=str(processed) if processed else None,
        )
        return item

    def _require_recording(self, params: dict, key: str = "recording_id") -> dict:
        recording_id = self._text(params, key)
        rec = self.database.get_recording(recording_id)
        if rec is None:
            raise not_found(
                f"Recording not found: {recording_id}", recording=recording_id
            )
        return rec

    def cmd_ping(self, params: dict) -> dict:
        return {
            "status": "pong",
            "version": __version__,
            "protocol": PROTOCOL_VERSION,
            "pid": os.getpid(),
            "uptime_seconds": round(time.monotonic() - self.started, 1),
        }

    def _capabilities(self) -> dict:
        have_whisper = deps.available("faster_whisper")
        return {
            "transcription": have_whisper,
            "transcription_error": (
                None
                if have_whisper
                else 'faster-whisper is not installed. Install it with: pip install -e "engine[asr]"'
            ),
            "llm": deps.available("llama_cpp"),
            "recording": deps.available("sounddevice"),
            "audio_decode": deps.available("av"),
        }

    def cmd_get_info(self, params: dict) -> dict:
        config = self.config
        memory = get_memory_info()
        return {
            "version": __version__,
            "protocol": PROTOCOL_VERSION,
            "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "python": platform.python_version(),
            "data_root": str(config.data_root),
            "db_path": str(config.database_path),
            "raw_audio_dir": str(config.raw_audio_dir),
            "processed_audio_dir": str(config.processed_audio_dir),
            "backups_dir": str(config.backups_dir),
            "models_dir": str(self.models.models_dir or config.models_dir),
            "logs_dir": str(config.logs_dir),
            "memory": {
                "total_mb": memory.get("total_mb"),
                "available_mb": memory.get("available_mb"),
                "rss_mb": memory.get("rss_mb"),
            },
            "capabilities": self._capabilities(),
            "warnings": list(self.warnings),
            "first_run": self.first_run,
            "recording_active": self.capture.active,
            "jobs": self.jobs.counts(),
        }

    def cmd_shutdown(self, params: dict) -> dict:
        self._stop.set()
        return {"stopping": True}

    def cmd_unload_models(self, params: dict) -> dict:
        before = get_memory_info().get("rss_mb") or 0
        busy = False
        unload = getattr(self.asr, "unload", None)
        if callable(unload) and unload(blocking=False) is False:
            busy = True
        rephrase_unload = getattr(self.rephraser, "unload", None)
        if callable(rephrase_unload) and not busy:
            rephrase_unload()
        release_memory()
        after = get_memory_info().get("rss_mb") or 0
        result = {"freed_mb": max(0, int(before - after))}
        if busy:
            result["busy"] = True
        return result

    def cmd_list_input_devices(self, params: dict) -> list:
        return self.capture.list_input_devices()

    def cmd_start_recording(self, params: dict) -> dict:
        preference = params.get("device")
        if preference in (None, ""):
            preference = self.config.input_device or None
        device = AudioCapture.resolve_device(preference)
        info = self.capture.start(device=device)
        return {key: info[key] for key in ("id", "started_at", "sample_rate", "device")}

    def cmd_recording_status(self, params: dict) -> dict:
        return self.capture.status()

    def cmd_cancel_recording(self, params: dict) -> dict:
        return {"cancelled": self.capture.cancel()}

    def cmd_stop_recording(self, params: dict) -> dict:
        wanted = self._flag(params, "process", True)
        info = self.capture.stop()
        warning = info.get("warning")
        try:
            self.database.add_recording(
                {
                    "id": info["id"],
                    "duration_seconds": info["duration_seconds"],
                    "raw_audio_path": info["path"],
                    "sample_rate": info["sample_rate"],
                    "status": "recorded",
                    "device_info": {
                        "source": "microphone",
                        "device": info.get("device"),
                    },
                }
            )
        except Exception as error:
            logger.error(
                "The recording %s was captured but could not be saved to the database: %s",
                info["id"],
                error,
            )
            raise SylvaError(
                SylvaErrorCode.STORAGE_FAILED,
                f"The recording was captured but could not be saved to the library ({error}). "
                f"The audio file is at {info['path']}.",
                {"path": info["path"]},
                error,
            ) from error
        job, process_error = self._maybe_process(info["id"], wanted)
        recording = self._summary(self.database.get_recording(info["id"]))
        if warning:
            recording["warning"] = warning
        return self._with_error({"recording": recording, "job": job}, process_error)

    @staticmethod
    def _with_error(result: dict, process_error: dict | None) -> dict:
        if process_error:
            result["process_error"] = process_error
        return result

    def _drop_stale_uploads(self) -> None:
        now = time.monotonic()
        with self._uploads_lock:
            for upload_id, upload in list(self._uploads.items()):
                if now - upload.created > UPLOAD_TTL_SECONDS:
                    upload.close()
                    upload.path.unlink(missing_ok=True)
                    del self._uploads[upload_id]

    def cmd_import_audio_begin(self, params: dict) -> dict:
        filename = self._text(params, "filename", maximum=500)
        extension = Path(filename).suffix.lower()
        if extension not in SUPPORTED_EXTENSIONS:
            raise SylvaError(
                SylvaErrorCode.AUDIO_FORMAT_INVALID,
                f"'{extension or 'this file type'}' is not a supported audio format.",
                {"supported": list(SUPPORTED_EXTENSIONS)},
            )
        size = params.get("size")
        if size is not None:
            try:
                size = int(size)
            except (TypeError, ValueError):
                raise invalid(
                    "'size' must be a number of bytes.", field="size"
                ) from None
            free = free_space_mb(self.config.tmp_dir)
            needed = size // (1024 * 1024) * 2 + 200
            if 0 <= free < needed:
                raise SylvaError(
                    SylvaErrorCode.DISK_FULL,
                    f"Not enough free disk space to import this file ({needed} MB needed, {free} MB free).",
                    {"needed_mb": needed, "free_space_mb": free},
                )
        self._drop_stale_uploads()
        with self._uploads_lock:
            if len(self._uploads) >= MAX_PARALLEL_UPLOADS:
                raise SylvaError(
                    SylvaErrorCode.BUSY,
                    "Too many imports are in progress. Wait for one to finish.",
                )
            upload_id = uuid.uuid4().hex
            path = self.config.tmp_dir / "uploads" / f"{upload_id}{extension}"
            path.parent.mkdir(parents=True, exist_ok=True)
            self._uploads[upload_id] = _Upload(upload_id, filename, path, size)
        return {"upload_id": upload_id}

    def _upload(self, params: dict) -> _Upload:
        upload_id = self._text(params, "upload_id", maximum=64)
        with self._uploads_lock:
            upload = self._uploads.get(upload_id)
        if upload is None:
            raise not_found("Unknown or expired upload.", upload_id=upload_id)
        return upload

    def cmd_import_audio_chunk(self, params: dict) -> dict:
        upload = self._upload(params)
        data = params.get("data")
        if not isinstance(data, str):
            raise invalid("'data' must be a base64 string.", field="data")
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise invalid("'data' is not valid base64.", field="data") from None
        if len(raw) > MAX_CHUNK_BYTES:
            raise invalid(
                f"A chunk may be at most {MAX_CHUNK_BYTES} bytes.", field="data"
            )
        with upload.lock:
            if upload.size is not None and upload.received + len(raw) > upload.size:
                raise invalid("More data was sent than announced.", field="data")
            try:
                upload.handle.write(raw)
            except OSError as error:
                raise translate_exception(
                    error,
                    default=SylvaErrorCode.STORAGE_FAILED,
                    path=upload.path.parent,
                ) from error
            upload.received += len(raw)
            return {"received_bytes": upload.received}

    def cmd_import_audio_abort(self, params: dict) -> dict:
        upload_id = self._text(params, "upload_id", maximum=64)
        with self._uploads_lock:
            upload = self._uploads.pop(upload_id, None)
        if upload is not None:
            upload.close()
            upload.path.unlink(missing_ok=True)
        return {"aborted": upload is not None}

    def cmd_import_audio_finish(self, params: dict) -> dict:
        wanted = self._flag(params, "process", True)
        upload = self._upload(params)
        with self._uploads_lock:
            self._uploads.pop(upload.id, None)
        with upload.lock:
            upload.close()
        try:
            if upload.received == 0:
                raise invalid("The uploaded file is empty.", field="upload_id")
            if upload.size is not None and upload.received != upload.size:
                raise invalid(
                    f"The upload is incomplete ({upload.received} of {upload.size} bytes).",
                    field="upload_id",
                )
            return self._finish_import(
                upload.path, upload.filename, move=True, wanted=wanted
            )
        except BaseException:
            upload.path.unlink(missing_ok=True)
            raise

    def cmd_import_audio_path(self, params: dict) -> dict:
        path = Path(self._text(params, "path", maximum=4096)).expanduser()
        return self._finish_import(
            path, path.name, move=False, wanted=self._flag(params, "process", True)
        )

    def _finish_import(
        self, path: Path, original_name: str, *, move: bool, wanted: bool
    ) -> dict:
        info = self.capture.import_audio(path, move=move)
        try:
            self.database.add_recording(
                {
                    "id": info["id"],
                    "duration_seconds": info.get("duration_seconds") or 0.0,
                    "raw_audio_path": info["path"],
                    "sample_rate": info.get("sample_rate") or 16000,
                    "status": "recorded",
                    "device_info": {"source": "import", "original_name": original_name},
                }
            )
        except Exception:
            Path(info["path"]).unlink(missing_ok=True)
            raise
        job, process_error = self._maybe_process(info["id"], wanted)
        recording = self._summary(self.database.get_recording(info["id"]))
        return self._with_error({"recording": recording, "job": job}, process_error)

    def _preflight(self) -> None:
        """Fail early (before queuing) when transcription cannot possibly work."""
        resolve = getattr(self.asr, "resolve_model", None)
        if not callable(resolve):
            return  # a test double: nothing to check
        if not deps.available("faster_whisper"):
            raise SylvaError(
                SylvaErrorCode.NOT_AVAILABLE,
                'Transcription needs faster-whisper, which is not installed. Install it with: pip install -e "engine[asr]"',
                {
                    "missing": "faster-whisper",
                    "install": 'pip install -e "engine[asr]"',
                },
            )
        self._configure_asr_if_idle()
        resolve()

    def _configure_asr_if_idle(self) -> None:
        if not self.jobs.busy:
            self._configure_asr()

    def _maybe_process(
        self, recording_id: str, wanted: bool
    ) -> tuple[dict | None, dict | None]:
        if not wanted:
            return None, None
        try:
            job = self._submit_process(recording_id)
            return self.jobs.describe(job), None
        except SylvaError as error:
            payload = error.to_dict()
            payload.pop("ok", None)
            return None, payload

    def _restore_status(self, recording_id: str) -> None:
        """A queued job was cancelled before it started: put the recording back as it was."""
        rec = self.database.get_recording(recording_id)
        if rec is not None and rec.get("status") == "queued":
            has_text = bool(self.database.get_transcripts(recording_id))
            self.database.update_recording(
                recording_id, status="done" if has_text else "recorded"
            )

    def _submit_process(self, recording_id: str) -> Job:
        rec = self.database.get_recording(recording_id)
        if rec is None:
            raise not_found(
                f"Recording not found: {recording_id}", recording=recording_id
            )
        existing = self.jobs.active_for_recording(recording_id)
        if existing is not None:
            return existing
        raw, processed = self._audio_state(rec)
        if raw is None and processed is None:
            raise not_found(
                "The audio file for this recording is missing, so it cannot be processed again.",
                recording=recording_id,
            )
        self._preflight()
        self.database.update_recording(recording_id, status="queued", error=None)
        return self.jobs.submit(
            "process",
            lambda job: self._run_process(job, recording_id),
            recording_id=recording_id,
            on_skipped=lambda job: self._restore_status(recording_id),
        )

    def _run_process(self, job: Job, recording_id: str) -> dict:
        config = copy.copy(self.config)
        self._configure_asr(config)
        if config.rephrase_enabled and config.rephrase_model:
            path = self.models.llm_path(config.rephrase_model)
            if path is None:
                job.warnings.append(
                    f"The language model '{config.rephrase_model}' is not downloaded, so rule-based rephrasing was used."
                )
            self.rephraser.model_path = str(path) if path else None
            self.rephraser.n_threads = config.effective_cpu_threads
        else:
            self.rephraser.model_path = None

        def progress(stage: str, fraction: float, message: str) -> None:
            job.update(stage, fraction, message)

        orchestrator = Orchestrator(
            config, self.database, self.asr, self.rephraser, self.models
        )
        started = time.monotonic()
        result = orchestrator.process(
            recording_id, progress=progress, cancelled=job.cancelled
        )
        job.warnings.extend(result.get("warnings", []))
        logger.info(
            "Processed %s in %.1f s (%s)",
            recording_id,
            time.monotonic() - started,
            result.get("model"),
        )
        job.update(message="Done")
        return {
            "language": result.get("language"),
            "characters": len(result.get("text", "")),
        }

    def cmd_process(self, params: dict) -> dict:
        recording_id = self._text(params, "recording_id")
        if self.capture.active and self.capture.recording_id == recording_id:
            raise SylvaError(
                SylvaErrorCode.BUSY, "This recording is still being recorded."
            )
        job = self._submit_process(recording_id)
        if self._flag(params, "wait", False):
            job.wait()
        return {"job": self.jobs.describe(job)}

    def cmd_cancel_job(self, params: dict) -> dict:
        job_id = self._text(params, "job_id", maximum=64)
        job = self.jobs.get(job_id)
        if job is None:
            raise not_found(f"Unknown job: {job_id}", job=job_id)
        if job.kind == "download_model" and job.status == "running":
            return {
                "cancelled": False,
                "reason": "A download that has already started cannot be interrupted; it will finish in the background.",
                "job": self.jobs.describe(job),
            }
        cancelled, job = self.jobs.cancel(job_id)
        return {"cancelled": cancelled, "job": self.jobs.describe(job) if job else None}

    def cmd_get_job(self, params: dict) -> dict:
        job_id = self._text(params, "job_id", maximum=64)
        job = self.jobs.get(job_id)
        if job is None:
            raise not_found(f"Unknown job: {job_id}", job=job_id)
        return self.jobs.describe(job)

    def cmd_list_jobs(self, params: dict) -> dict:
        return {"jobs": [self.jobs.describe(job) for job in self.jobs.list()]}

    def cmd_list_recordings(self, params: dict) -> dict:
        limit = self._int(params, "limit", 50, 1, 200)
        offset = self._int(params, "offset", 0, 0, 10**9)
        tag = self._optional_text(params, "tag", maximum=100)
        status = self._optional_text(params, "status", maximum=20)
        if status is not None and status not in STATUSES:
            raise invalid(
                f"'status' must be one of: {', '.join(STATUSES)}.", field="status"
            )
        items = self.database.list_recordings(
            tag=tag, status=status, limit=limit, offset=offset
        )
        total = self.database.count_recordings(tag=tag, status=status)
        return {
            "items": [self._summary(item) for item in items],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    def cmd_get_recording(self, params: dict) -> dict:
        return self._detail(self._require_recording(params))

    def cmd_get_transcripts(self, params: dict) -> dict:
        rec = self._require_recording(params)
        transcripts = self.database.get_transcripts(rec["id"])
        return {
            "recording": self._detail(rec),
            "transcripts": {
                tier: transcripts[tier] for tier in TIERS if tier in transcripts
            },
        }

    def cmd_delete_recording(self, params: dict) -> dict:
        rec = self._require_recording(params)
        if self.jobs.active_for_recording(rec["id"]) is not None:
            raise SylvaError(
                SylvaErrorCode.BUSY,
                "This recording is being processed. Cancel the job first.",
            )
        if self.capture.active and self.capture.recording_id == rec["id"]:
            raise SylvaError(
                SylvaErrorCode.BUSY, "This recording is still being recorded."
            )
        row = self.database.delete_recording(rec["id"])
        removed = remove_audio_files(
            [row.get("raw_audio_path"), row.get("processed_audio_path")] if row else [],
            self.config.data_root,
        )
        return {"deleted": row is not None, "files_removed": removed}

    def cmd_list_tags(self, params: dict) -> list:
        return self.database.list_tags_with_counts()

    def _tag_change(self, params: dict, add: bool) -> dict:
        rec = self._require_recording(params)
        tag = self._text(params, "tag", maximum=200)
        try:
            if add:
                self.database.tag_recording(rec["id"], tag)
            else:
                self.database.untag_recording(rec["id"], tag)
        except ValueError as error:
            raise invalid(str(error), field="tag") from error
        except LookupError as error:
            raise not_found(str(error), recording=rec["id"]) from error
        return {"tags": self.database.get_recording(rec["id"])["tags"]}

    def cmd_tag_recording(self, params: dict) -> dict:
        return self._tag_change(params, True)

    def cmd_untag_recording(self, params: dict) -> dict:
        return self._tag_change(params, False)

    def cmd_search(self, params: dict) -> dict:
        query = self._optional_text(params, "query", maximum=500) or ""
        limit = self._int(params, "limit", 30, 1, 200)
        offset = self._int(params, "offset", 0, 0, 10**9)
        tier = self._optional_text(params, "tier", maximum=20)
        if tier is not None and tier not in TIERS:
            raise invalid(f"'tier' must be one of: {', '.join(TIERS)}.", field="tier")
        with self.database.lock:
            rows = search_transcripts(
                self.database.connection,
                query,
                tier=tier,
                date_from=self._optional_text(params, "date_from", maximum=10),
                date_to=self._optional_text(params, "date_to", maximum=10),
                tag=self._optional_text(params, "tag", maximum=100),
                limit=limit + 1,
                offset=offset,
            )
        return {
            "items": rows[:limit],
            "query": query,
            "limit": limit,
            "offset": offset,
            "has_more": len(rows) > limit,
        }

    def cmd_statistics(self, params: dict) -> dict:
        try:
            result = self.database.statistics()
        except SylvaError:
            raise
        except Exception as error:  # noqa: BLE001
            raise SylvaError(
                SylvaErrorCode.STATISTICS_FAILED,
                f"Could not compute statistics: {error}",
                original_error=error,
            ) from error
        result["storage"] = storage_stats(
            self.config.data_root, self.config.backups_dir
        )
        return result

    def _settings_payload(self) -> dict:
        return {
            "settings": self.config.to_dict(),
            "choices": {
                "model_size": list(MODEL_SIZES),
                "device": list(DEVICES),
                "compute_type": list(COMPUTE_TYPES),
                "languages": LANGUAGES,
            },
            "runtime": plan_runtime(
                self.config, get_memory_info(), self.models.installed_asr_names()
            ),
        }

    def cmd_get_settings(self, params: dict) -> dict:
        return self._settings_payload()

    def cmd_update_settings(self, params: dict) -> dict:
        settings = params.get("settings")
        if not isinstance(settings, dict):
            raise invalid("'settings' must be an object.", field="settings")
        known = set(self.config.to_dict())
        for key, value in settings.items():
            if key in LEGACY_KEYS:
                continue
            if key not in known:
                raise invalid(f"Unknown setting: {key}", field=key)
            try:
                validate_setting(key, value, strict=True)
            except ValueError as error:
                raise invalid(str(error), field=key) from error
        try:
            changed = self.config.apply(settings, strict=True)
        except ValueError as error:
            raise invalid(str(error)) from error
        if changed:
            try:
                self.config.save_to_db(self.database)
            except Exception as error:  # noqa: BLE001
                raise translate_exception(
                    error, default=SylvaErrorCode.STORAGE_FAILED
                ) from error
            self.config.ensure_directories()
            self._configure_asr_if_idle()
            logger.info("Settings changed: %s", ", ".join(changed))
        return self._settings_payload()

    def cmd_list_models(self, params: dict) -> list:
        selected = (
            Path(self.config.model_path).name
            if self.config.model_path
            else self.config.model_size
        )
        return self.models.list_models(
            selected_asr=selected, selected_llm=self.config.rephrase_model
        )

    def _known_model(self, name: str) -> str:
        """``"asr"`` or ``"llm"`` for a model name the app can manage."""
        if name in LLM_MODELS:
            return "llm"
        if name in ASR_MODELS or self.models._asr_repo(name):
            return "asr"
        raise not_found(f"Unknown model: {name}", model=name)

    def cmd_download_model(self, params: dict) -> dict:
        name = self._text(params, "name", maximum=100)
        kind = self._known_model(name)
        existing = self.jobs.active_for_model(name)
        if existing is not None:
            return {"job": self.jobs.describe(existing)}

        def run(job: Job) -> dict:
            def progress(fraction: float, message: str) -> None:
                job.update("downloading", fraction, message)

            job.update("downloading", 0.0, f"Downloading {name}")
            if kind == "llm":
                self.models.download_llm(name, progress)
            else:
                self.models.download_asr(name, progress)
            job.update("downloading", 1.0, "Downloaded")
            self._configure_asr_if_idle()
            return {"model": name}

        job = self.jobs.submit("download_model", run, model=name)
        return {"job": self.jobs.describe(job)}

    def cmd_delete_model(self, params: dict) -> dict:
        name = self._text(params, "name", maximum=100)
        self._known_model(name)
        if self.jobs.active_for_model(name) is not None:
            raise SylvaError(SylvaErrorCode.BUSY, "This model is being downloaded.")
        if self.jobs.busy:
            raise SylvaError(
                SylvaErrorCode.BUSY,
                "Wait for the current job to finish before deleting a model.",
            )
        unload = getattr(self.asr, "unload", None)
        if callable(unload):
            unload(blocking=True)
        freed = self.models.delete(name)
        return {"deleted": freed > 0, "freed_bytes": freed}

    def cmd_backup(self, params: dict) -> dict:
        mode = self._optional_text(params, "mode", maximum=20) or "database"
        if mode not in ("database", "full"):
            raise invalid("'mode' must be 'database' or 'full'.", field="mode")
        label = self._optional_text(params, "label", maximum=40)
        self.config.ensure_directories()
        lock = (
            self.database.lock
        )  # held only while SQLite copies the pages, not while audio is copied
        if mode == "full":
            info = backup_full(
                self.database.connection,
                self.config.data_root,
                self.config.backups_dir,
                label=label,
                keep=30,
                lock=lock,
            )
            return {"mode": "full", **info}
        path = backup_database(
            self.database.connection,
            self.config.backups_dir,
            label=label,
            keep=30,
            lock=lock,
        )
        return {"mode": "database", "db_path": str(path)}

    def cmd_list_backups(self, params: dict) -> list:
        return list_backups(self.config.backups_dir)

    def cmd_restore_backup(self, params: dict) -> dict:
        name = self._text(params, "name", maximum=500)
        if self.capture.active:
            raise SylvaError(
                SylvaErrorCode.BUSY, "Stop the recording before restoring a backup."
            )
        if self.jobs.busy:
            raise SylvaError(
                SylvaErrorCode.BUSY,
                "Wait for running jobs to finish before restoring a backup.",
            )
        path = find_backup(self.config.backups_dir, name)
        summary = validate_backup(path)
        with self.database.lock:
            safety = backup_database(
                self.database.connection,
                self.config.backups_dir,
                label="before_restore",
                keep=30,
                lock=self.database.lock,
            )
            self.database.restore_from(path)
            self.config.save_to_db(
                self.database
            )  # keep this computer's settings, not the backup's
        manifest = next(
            (
                item["manifest_path"]
                for item in list_backups(self.config.backups_dir)
                if item["name"] == path.name
            ),
            None,
        )
        restored_audio = restore_audio(manifest, self.config.data_root)
        return {
            "restored": path.name,
            "recordings": summary["recordings"],
            "audio_files_restored": restored_audio,
            "safety_backup": str(safety),
        }

    def cmd_storage_stats(self, params: dict) -> dict:
        return storage_stats(self.config.data_root, self.config.backups_dir)


def serve() -> None:
    """Run the engine on stdin/stdout. Everything else a library prints goes to stderr."""
    protocol_out = sys.stdout
    sys.stdout = sys.stderr  # stdout belongs to the protocol
    root = Path(os.environ.get("SYLVA_DATA_ROOT") or default_data_root())
    setup_logging(root / "logs")
    logger.info("Sylva engine %s starting (data: %s)", __version__, root)
    server = IPCServer(root)
    try:
        server.serve(stdin=sys.stdin.buffer, stdout=protocol_out)
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
        logger.info("Sylva engine stopped")


def start_server() -> None:
    serve()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("--version", "-V"):
        print(f"sylva-engine {__version__} (protocol {PROTOCOL_VERSION})")
        return 0
    if argv and argv[0] == "--self-check":
        report = deps.self_check()
        print(
            json.dumps(
                {
                    "engine": __version__,
                    "python": sys.version.split()[0],
                    "components": report,
                },
                indent=2,
            )
        )
        return 1 if any(entry["ok"] is False for entry in report.values()) else 0
    if argv and argv[0] in ("--help", "-h"):
        print(
            "sylva-engine: the Sylva speech-to-text engine.\n"
            "Run without arguments to serve the JSON protocol on stdin/stdout (the desktop app does this).\n"
            "Environment: SYLVA_DATA_ROOT (data folder), SYLVA_LOG_LEVEL.\n"
            "Options: --version, --self-check (load every optional component and say what works), --help"
        )
        return 0
    serve()
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    os._exit(0)
