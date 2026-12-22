"""The single-worker job queue behind process / download jobs."""

import threading
import time

import pytest

from engine.errors import Cancelled, SylvaError, SylvaErrorCode
from engine.jobs import MAX_HISTORY, JobManager


@pytest.fixture
def jobs():
    manager = JobManager()
    yield manager
    manager.shutdown(timeout=5)


def gate():
    """A job function that waits until released; returns ``(func, started, release)``."""
    started, release = threading.Event(), threading.Event()

    def func(job):
        started.set()
        while not release.wait(0.01):
            if job.cancelled():
                raise Cancelled()
        return "finished"

    return func, started, release


class TestRunning:
    def test_a_job_runs_and_reports(self, jobs):
        def work(job):
            job.update("working", 0.4, "halfway")
            return {"answer": 42}

        job = jobs.submit("process", work, recording_id="r1")
        assert job.wait(5)
        info = jobs.describe(job)
        assert info["status"] == "done" and info["progress"] == 1.0 and info["stage"] == "done"
        assert info["message"] == "halfway" and info["recording_id"] == "r1" and info["type"] == "process"
        assert job.result == {"answer": 42}
        assert info["queue_position"] is None and info["started_at"] and info["finished_at"]
        assert info["warnings"] == []

    def test_ids_are_unique_and_lookup_works(self, jobs):
        a = jobs.submit("process", lambda job: None)
        b = jobs.submit("process", lambda job: None)
        assert a.id != b.id and jobs.get(a.id) is a and jobs.get("nope") is None

    def test_only_one_job_runs_at_a_time_and_in_order(self, jobs):
        running, peak, order = [0], [0], []
        lock = threading.Lock()

        def work(name):
            def run(job):
                with lock:
                    running[0] += 1
                    peak[0] = max(peak[0], running[0])
                time.sleep(0.02)
                order.append(name)
                with lock:
                    running[0] -= 1

            return run

        submitted = [jobs.submit("process", work(i)) for i in range(5)]
        assert all(job.wait(5) for job in submitted)
        assert peak[0] == 1 and order == [0, 1, 2, 3, 4]

    def test_sylva_errors_keep_their_code_and_message(self, jobs):
        def fail(job):
            raise SylvaError(SylvaErrorCode.MODEL_MISSING, "no model")

        job = jobs.submit("process", fail)
        job.wait(5)
        assert (job.status, job.error, job.error_code) == ("failed", "no model", "MODEL_MISSING")

    def test_unexpected_exceptions_do_not_kill_the_worker(self, jobs):
        def boom(job):
            raise RuntimeError("kaput")

        job = jobs.submit("process", boom)
        job.wait(5)
        assert job.status == "failed" and job.error == "kaput" and job.error_code == "INTERNAL_ERROR"
        after = jobs.submit("process", lambda job: "still alive")
        assert after.wait(5) and after.status == "done"

    def test_progress_is_capped_at_one(self, jobs):
        job = jobs.submit("process", lambda j: j.update(progress=7))
        job.wait(5)
        assert job.progress == 1.0

    def test_progress_never_decreases(self, jobs):
        seen = []

        def work(job):
            for value in (0.5, 0.3, 0.8, 0.1):
                job.update(progress=value)
                seen.append(job.to_dict()["progress"])

        jobs.submit("process", work).wait(5)
        assert seen == [0.5, 0.5, 0.8, 0.8]


class TestCancelling:
    def test_cancelling_a_queued_job_is_instant_and_it_never_runs(self, jobs):
        func, started, release = gate()
        ran = []
        skipped = []
        first = jobs.submit("process", func)
        second = jobs.submit("process", lambda job: ran.append(1), on_skipped=skipped.append)
        started.wait(5)
        assert jobs.queue_position(second) == 1
        cancelled, job = jobs.cancel(second.id)
        assert cancelled and job is second and second.status == "cancelled"
        assert skipped == [second]
        release.set()
        first.wait(5)
        time.sleep(0.05)
        assert ran == []

    def test_cancelling_a_running_job_sets_the_flag(self, jobs):
        func, started, release = gate()
        job = jobs.submit("process", func)
        started.wait(5)
        cancelled, _ = jobs.cancel(job.id)
        assert cancelled
        assert job.wait(5) and job.status == "cancelled"

    def test_finished_and_unknown_jobs_cannot_be_cancelled(self, jobs):
        job = jobs.submit("process", lambda j: None)
        job.wait(5)
        assert jobs.cancel(job.id) == (False, job)
        assert jobs.cancel("j_999") == (False, None)

    def test_a_job_that_raises_cancelled_is_marked_cancelled(self, jobs):
        def stop(job):
            raise Cancelled()

        job = jobs.submit("process", stop)
        job.wait(5)
        assert job.status == "cancelled" and job.error is None

    def test_queued_jobs_with_the_flag_already_set_are_not_started(self, jobs):
        func, started, release = gate()
        ran = []
        first = jobs.submit("process", func)
        second = jobs.submit("process", lambda job: ran.append(1))
        started.wait(5)
        second._cancel.set()  # e.g. a shutdown in progress
        release.set()
        first.wait(5)
        assert second.wait(5) and second.status == "cancelled" and ran == []


class TestQuerying:
    def test_queue_positions(self, jobs):
        func, started, release = gate()
        a = jobs.submit("process", func)
        b = jobs.submit("process", lambda j: None)
        c = jobs.submit("process", lambda j: None)
        started.wait(5)
        assert [jobs.queue_position(x) for x in (a, b, c)] == [0, 1, 2]
        assert jobs.describe(b)["queue_position"] == 1
        assert jobs.counts() == {"running": 1, "queued": 2} and jobs.busy
        release.set()
        c.wait(5)
        assert jobs.queue_position(c) is None and not jobs.busy

    def test_finding_active_jobs(self, jobs):
        func, started, release = gate()
        process = jobs.submit("process", func, recording_id="rec")
        download = jobs.submit("download_model", lambda j: None, model="small")
        started.wait(5)
        assert jobs.active_for_recording("rec") is process
        assert jobs.active_for_recording("other") is None
        assert jobs.active_for_model("small") is download
        assert jobs.active_for_model("tiny") is None
        release.set()
        download.wait(5)
        assert jobs.active_for_recording("rec") is None and jobs.active_for_model("small") is None

    def test_a_download_is_not_a_processing_job(self, jobs):
        func, started, release = gate()
        job = jobs.submit("download_model", func, recording_id="rec", model="rec")
        started.wait(5)
        assert jobs.active_for_recording("rec") is None
        release.set()
        job.wait(5)

    def test_listing(self, jobs):
        made = [jobs.submit("process", lambda j: None) for _ in range(3)]
        made[-1].wait(5)
        assert [job.id for job in jobs.list()] == [job.id for job in made]

    def test_history_is_trimmed(self, jobs):
        made = [jobs.submit("process", lambda j: None) for _ in range(MAX_HISTORY + 20)]
        made[-1].wait(10)
        extra = jobs.submit("process", lambda j: None)
        extra.wait(5)
        assert len(jobs.list()) <= MAX_HISTORY + 1
        assert jobs.get(extra.id) is extra and jobs.get(made[0].id) is None


class TestIdleHook:
    def test_called_once_the_queue_drains(self):
        calls = []
        manager = JobManager(on_idle=lambda: calls.append(time.monotonic()))
        try:
            func, started, release = gate()
            first = manager.submit("process", func)
            second = manager.submit("process", lambda j: None)
            started.wait(5)
            release.set()
            second.wait(5)
            for _ in range(100):
                if calls:
                    break
                time.sleep(0.01)
            assert len(calls) == 1
            assert first.status == "done"
        finally:
            manager.shutdown(5)

    def test_a_failing_hook_does_not_break_the_queue(self):
        manager = JobManager(on_idle=lambda: 1 / 0)
        try:
            manager.submit("process", lambda j: None).wait(5)
            assert manager.submit("process", lambda j: "ok").wait(5)
        finally:
            manager.shutdown(5)


class TestShutdown:
    def test_everything_is_cancelled_and_new_jobs_are_refused(self):
        manager = JobManager()
        func, started, release = gate()
        running = manager.submit("process", func)
        ran = []
        queued = manager.submit("process", lambda job: ran.append(1))
        started.wait(5)
        manager.shutdown(timeout=5)
        assert running.status == "cancelled" and queued.status == "cancelled" and ran == []
        with pytest.raises(SylvaError) as caught:
            manager.submit("process", lambda j: None)
        assert caught.value.code == SylvaErrorCode.BUSY
        release.set()

    def test_shutdown_is_quick_when_idle(self):
        manager = JobManager()
        started = time.monotonic()
        manager.shutdown(timeout=5)
        assert time.monotonic() - started < 1
