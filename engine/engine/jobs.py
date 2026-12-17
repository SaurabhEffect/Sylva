"""Single-worker queue for memory-intensive tasks."""

from __future__ import annotations

import itertools
import logging
import queue
import threading
import traceback
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from engine.errors import Cancelled, SylvaError, SylvaErrorCode, translate_exception

logger = logging.getLogger(__name__)

MAX_HISTORY = 50


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Job:
    def __init__(
        self,
        job_id: str,
        kind: str,
        func: Callable[[Job], Any],
        recording_id: str | None = None,
        model: str | None = None,
        on_skipped: Callable[[Job], None] | None = None,
    ):
        self.id = job_id
        self.kind = kind
        self.recording_id = recording_id
        self.model = model
        self.status = "queued"
        self.stage = "queued"
        self.progress = 0.0
        self.message = "Waiting in the queue"
        self.error: str | None = None
        self.error_code: str | None = None
        self.warnings: list[str] = []
        self.result: Any = None
        self.created_at = _now()
        self.started_at: str | None = None
        self.finished_at: str | None = None
        self._func = func
        self._on_skipped = on_skipped
        self._cancel = threading.Event()
        self._done = threading.Event()
        self._lock = threading.Lock()

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def update(
        self,
        stage: str | None = None,
        progress: float | None = None,
        message: str | None = None,
    ) -> None:
        with self._lock:
            if stage is not None:
                self.stage = stage
            if progress is not None:
                self.progress = max(self.progress, min(1.0, float(progress)))
            if message is not None:
                self.message = message

    @property
    def finished(self) -> bool:
        return self.status in ("done", "failed", "cancelled")

    @property
    def active(self) -> bool:
        return self.status in ("queued", "running")

    def wait(self, timeout: float | None = None) -> bool:
        return self._done.wait(timeout)

    def to_dict(self, queue_position: int | None = None) -> dict:
        with self._lock:
            return {
                "id": self.id,
                "type": self.kind,
                "recording_id": self.recording_id,
                "model": self.model,
                "status": self.status,
                "stage": self.stage,
                "progress": round(self.progress, 4),
                "message": self.message,
                "error": self.error,
                "error_code": self.error_code,
                "warnings": list(self.warnings),
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "queue_position": queue_position,
            }


class JobManager:
    def __init__(self, on_idle: Callable[[], None] | None = None):
        self._jobs: OrderedDict[str, Job] = OrderedDict()
        self._queue: queue.Queue[Job | None] = queue.Queue()
        self._lock = threading.RLock()
        self._counter = itertools.count(1)
        self._running: Job | None = None
        self._on_idle = on_idle
        self._stopping = False
        self._worker = threading.Thread(
            target=self._loop, name="job-worker", daemon=True
        )
        self._worker.start()

    def submit(
        self,
        kind: str,
        func: Callable[[Job], Any],
        *,
        recording_id: str | None = None,
        model: str | None = None,
        on_skipped: Callable[[Job], None] | None = None,
    ) -> Job:
        with self._lock:
            if self._stopping:
                raise SylvaError(SylvaErrorCode.BUSY, "The engine is shutting down.")
            job = Job(
                f"j_{next(self._counter)}", kind, func, recording_id, model, on_skipped
            )
            self._jobs[job.id] = job
            self._trim()
            self._queue.put(job)
            return job

    def _trim(self) -> None:
        finished = [job_id for job_id, job in self._jobs.items() if job.finished]
        for job_id in finished[: max(0, len(finished) - MAX_HISTORY)]:
            del self._jobs[job_id]

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def queue_position(self, job: Job) -> int | None:
        """0 for the running job, 1.. for waiting ones, ``None`` once finished."""
        with self._lock:
            if job.status == "running":
                return 0
            if job.status != "queued":
                return None
            waiting = [item for item in self._jobs.values() if item.status == "queued"]
            return waiting.index(job) + 1 if job in waiting else None

    def describe(self, job: Job) -> dict:
        return job.to_dict(self.queue_position(job))

    def list(self) -> list[Job]:
        with self._lock:
            return list(self._jobs.values())

    def active_for_recording(self, recording_id: str) -> Job | None:
        with self._lock:
            for job in self._jobs.values():
                if (
                    job.recording_id == recording_id
                    and job.kind == "process"
                    and job.active
                ):
                    return job
        return None

    def active_for_model(self, model: str) -> Job | None:
        with self._lock:
            for job in self._jobs.values():
                if job.model == model and job.kind == "download_model" and job.active:
                    return job
        return None

    def counts(self) -> dict:
        with self._lock:
            return {
                "running": sum(
                    1 for job in self._jobs.values() if job.status == "running"
                ),
                "queued": sum(
                    1 for job in self._jobs.values() if job.status == "queued"
                ),
            }

    @property
    def busy(self) -> bool:
        with self._lock:
            return any(job.active for job in self._jobs.values())

    def cancel(self, job_id: str) -> tuple[bool, Job | None]:
        """``(cancelled, job)``; finished jobs cannot be cancelled."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.finished:
                return False, job
            job._cancel.set()
            if job.status == "queued":
                self._finish(job, "cancelled", message="Cancelled")
                self._skip(job)
            else:
                job.update(message="Cancelling…")
            return True, job

    def _skip(self, job: Job) -> None:
        if job._on_skipped is not None:
            try:
                job._on_skipped(job)
            except Exception:  # noqa: BLE001
                logger.exception("on_skipped hook failed for %s", job.id)

    def _finish(
        self,
        job: Job,
        status: str,
        *,
        message: str | None = None,
        error: str | None = None,
        code: str | None = None,
    ) -> None:
        with job._lock:
            job.status = status
            job.finished_at = _now()
            if status == "done":
                job.progress = 1.0
                job.stage = "done"
            if message is not None:
                job.message = message
            job.error = error
            job.error_code = code
        job._done.set()

    def _loop(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            with self._lock:
                if job.finished:
                    continue
                if job._cancel.is_set():
                    self._finish(job, "cancelled", message="Cancelled")
                    skipped = job
                    job = None
                else:
                    job.status = "running"
                    job.started_at = _now()
                    job.stage = "starting"
                    job.message = "Starting"
                    self._running = job
            if job is None:
                self._skip(skipped)
                continue
            try:
                job.result = job._func(job)
                self._finish(
                    job,
                    "done",
                    message=job.message if job.message != "Starting" else "Done",
                )
            except Cancelled:
                self._finish(job, "cancelled", message="Cancelled")
            except SylvaError as error:
                logger.warning(
                    "Job %s failed: [%s] %s", job.id, error.code.value, error.message
                )
                self._finish(
                    job,
                    "failed",
                    message="Failed",
                    error=error.message,
                    code=error.code.value,
                )
            except Exception as error:  # noqa: BLE001
                logger.error("Job %s crashed:\n%s", job.id, traceback.format_exc())
                translated = translate_exception(
                    error, default=SylvaErrorCode.INTERNAL_ERROR
                )
                self._finish(
                    job,
                    "failed",
                    message="Failed",
                    error=translated.message,
                    code=translated.code.value,
                )
            finally:
                with self._lock:
                    self._running = None
                    idle = self._queue.empty()
                if idle and self._on_idle is not None:
                    try:
                        self._on_idle()
                    except Exception:
                        logger.exception("idle hook failed")

    def shutdown(self, timeout: float = 10.0) -> None:
        """Cancel everything and stop the worker (waits briefly for the running job to notice)."""
        with self._lock:
            self._stopping = True
            for job in self._jobs.values():
                if not job.finished:
                    job._cancel.set()
        self._queue.put(None)
        self._worker.join(timeout)
