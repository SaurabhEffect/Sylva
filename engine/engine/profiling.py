"""Measure transcription time and resident memory on this machine."""

from __future__ import annotations
import argparse
import json
import os
import platform
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from engine import __version__


def current_rss_mb() -> float:
    """Resident memory of this process in MB (0.0 if it cannot be read)."""
    try:
        import psutil

        return psutil.Process().memory_info().rss / (1024 * 1024)
    except ImportError:
        try:
            with open("/proc/self/statm") as handle:
                return (
                    int(handle.read().split()[1])
                    * os.sysconf("SC_PAGE_SIZE")
                    / (1024 * 1024)
                )
        except (OSError, ValueError, IndexError, AttributeError):
            return 0.0


class PeakSampler:
    """Samples the process' resident memory in the background and remembers the maximum."""

    def __init__(self, interval: float = 0.05):
        self.interval = interval
        self.peak = current_rss_mb()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="rss-sampler", daemon=True
        )

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self.peak = max(self.peak, current_rss_mb())

    def __enter__(self) -> PeakSampler:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join(timeout=1)
        self.peak = max(self.peak, current_rss_mb())


def _synthetic_wav(path: Path, seconds: int) -> None:
    """Speech-like noise bursts with pauses, so the audio side has something to do."""
    import numpy as np
    from engine.audio.wavio import SAMPLE_RATE, write_wav

    rng = np.random.default_rng(0)
    parts = []
    remaining = seconds * SAMPLE_RATE
    while remaining > 0:
        burst = min(remaining, int(rng.uniform(2, 9) * SAMPLE_RATE))
        t = np.arange(burst) / SAMPLE_RATE
        parts.append(
            (
                2500
                * np.sin(2 * np.pi * 180 * t)
                * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * t))
            ).astype("<i2")
        )
        remaining -= burst
        pause = min(remaining, int(rng.uniform(0.5, 3) * SAMPLE_RATE))
        parts.append((rng.normal(0, 12, pause)).astype("<i2"))
        remaining -= pause
    write_wav(path, np.concatenate(parts))


def profile(
    audio: Path | None,
    *,
    synthetic_seconds: int = 0,
    model: str = "small",
    memory_saver: bool = False,
    beam_size: int | None = None,
    cpu_threads: int = 0,
    language: str | None = None,
    data_root: Path | None = None,
    run_asr: bool = True,
) -> dict:
    """Run the pipeline once on ``audio`` (or generated audio) and return the measurements."""
    workdir = Path(
        tempfile.mkdtemp(prefix="sylva-profile-")
    )  # converted audio can be large: always removed
    try:
        return _profile(
            workdir,
            audio,
            synthetic_seconds=synthetic_seconds,
            model=model,
            memory_saver=memory_saver,
            beam_size=beam_size,
            cpu_threads=cpu_threads,
            language=language,
            data_root=data_root,
            run_asr=run_asr,
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _profile(
    workdir: Path,
    audio: Path | None,
    *,
    synthetic_seconds: int,
    model: str,
    memory_saver: bool,
    beam_size: int | None,
    cpu_threads: int,
    language: str | None,
    data_root: Path | None,
    run_asr: bool,
) -> dict:
    from engine.audio.preprocess import prepare_audio
    from engine.audio.vad import detect_speech
    from engine.audio.wavio import is_canonical
    from engine.config import Config, default_data_root
    from engine.memory_saver import get_memory_info, release_memory
    from engine.models import ModelManager
    from engine.pipeline.windowed import transcribe_wav

    baseline = current_rss_mb()
    memory = get_memory_info()
    config = Config(
        data_root or default_data_root()
    )  # where the app keeps the downloaded models
    config.model_size = model
    config.memory_saver_mode = memory_saver
    if beam_size:
        config.beam_size = beam_size
    config.cpu_threads = cpu_threads
    config.language = language or None
    report: dict = {
        "sylva": __version__,
        "system": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "total_ram_mb": memory.get("total_mb"),
            "available_ram_mb": memory.get("available_mb"),
        },
        "settings": {
            "model": model,
            "memory_saver": memory_saver,
            "beam_size": config.effective_beam_size,
            "window_seconds": config.window_seconds,
            "cpu_threads": config.effective_cpu_threads or "auto",
        },
        "rss_mb": {"baseline": round(baseline, 1)},
        "seconds": {},
    }

    if audio is None:
        audio = workdir / "synthetic.wav"
        _synthetic_wav(audio, synthetic_seconds)
        report["audio"] = {
            "source": f"synthetic {synthetic_seconds} s (noise bursts; not real speech)"
        }
    else:
        report["audio"] = {"source": str(audio)}

    with PeakSampler() as sampler:
        started = time.monotonic()
        t = time.monotonic()
        source = audio
        if not is_canonical(audio):
            source = workdir / "prepared.wav"
            prepare_audio(audio, source)
        report["seconds"]["prepare"] = round(time.monotonic() - t, 2)

        t = time.monotonic()
        speech = detect_speech(source)
        report["seconds"]["voice_activity"] = round(time.monotonic() - t, 2)
        duration = speech["duration_seconds"]
        report["audio"].update(
            duration_seconds=round(duration, 1),
            speech_seconds=round(
                sum(end - start for start, end in speech["regions"]), 1
            ),
        )

        if run_asr:
            from engine.asr.engine import ASREngine

            models = ModelManager(config.models_dir)
            asr = ASREngine(models=models)
            asr.configure(config, models)
            asr.resolve_model()  # raises MODEL_MISSING with instructions
            t = time.monotonic()
            asr._load()
            report["seconds"]["model_load"] = round(time.monotonic() - t, 2)
            report["rss_mb"]["after_model_load"] = round(current_rss_mb(), 1)
            t = time.monotonic()
            result = transcribe_wav(
                asr,
                source,
                language=config.language,
                window_seconds=config.window_seconds,
                speech=speech,
                trim_memory=memory_saver,
            )
            report["seconds"]["transcribe"] = round(time.monotonic() - t, 2)
            report["transcript"] = {
                "language": result["language"],
                "characters": len(result["text"]),
                "segments": len(result["segments"]),
            }
            asr.unload(blocking=True)
            report["rss_mb"]["after_unload"] = round(current_rss_mb(), 1)
        total = time.monotonic() - started
    release_memory()
    report["seconds"]["total"] = round(total, 2)
    if duration:
        report["real_time_factor"] = round(
            total / duration, 3
        )  # below 1.0 = faster than real time
    peak = max(sampler.peak, baseline)
    report["rss_mb"]["peak"] = round(peak, 1)
    report["rss_mb"]["peak_over_baseline"] = round(peak - baseline, 1)
    try:
        import resource

        peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        report["rss_mb"]["os_reported_peak"] = round(
            peak_kb / (1024 if sys.platform != "darwin" else 1024 * 1024), 1
        )
    except (ImportError, AttributeError):
        pass
    return report


def _print(report: dict) -> None:
    print(f"\nSylva {report['sylva']} on {report['system']['platform']}")
    print(
        f"RAM: {report['system']['total_ram_mb']} MB total, {report['system']['available_ram_mb']} MB free at start"
    )
    print(
        f"Audio: {report['audio']['source']}  ({report['audio'].get('duration_seconds')} s, "
        f"{report['audio'].get('speech_seconds')} s of speech)"
    )
    settings = report["settings"]
    print(
        f"Settings: model={settings['model']} memory_saver={settings['memory_saver']} "
        f"beam={settings['beam_size']} window={settings['window_seconds']} s threads={settings['cpu_threads']}"
    )
    print("\nTime (seconds)")
    for stage, value in report["seconds"].items():
        print(f"  {stage:<16}{value:>8}")
    if "real_time_factor" in report:
        print(
            f"  real-time factor {report['real_time_factor']}  (below 1.0 is faster than real time)"
        )
    print("\nMemory (MB resident)")
    for key, value in report["rss_mb"].items():
        print(f"  {key:<20}{value:>8}")
    if "transcript" in report:
        print(
            f"\nTranscript: {report['transcript']['characters']} characters in {report['transcript']['segments']} segments"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engine.profiling", description=__doc__.split("\n\n")[0]
    )
    parser.add_argument(
        "audio",
        nargs="?",
        type=Path,
        help="audio file to transcribe (any supported format)",
    )
    parser.add_argument(
        "--synthetic",
        type=int,
        metavar="SECONDS",
        help="generate this much test audio instead of reading a file",
    )
    parser.add_argument(
        "--no-model",
        action="store_true",
        help="measure only the audio side (conversion, voice detection); no speech model needed",
    )
    parser.add_argument(
        "--model", default="small", help="Whisper model name (default: small)"
    )
    parser.add_argument(
        "--memory-saver",
        action="store_true",
        help="use the low-RAM settings (greedy decoding, short windows)",
    )
    parser.add_argument(
        "--beam", type=int, help="beam size (default 5, or 1 with --memory-saver)"
    )
    parser.add_argument(
        "--threads", type=int, default=0, help="CPU threads (default: automatic)"
    )
    parser.add_argument("--language", help="force a language code such as hi or en")
    parser.add_argument(
        "--data-root",
        type=Path,
        help="Sylva data folder that holds the downloaded models",
    )
    parser.add_argument("--output", type=Path, help="also write the report as JSON")
    parser.add_argument(
        "--download",
        metavar="MODEL",
        help="download this Whisper model first (needs internet)",
    )
    args = parser.parse_args(argv)

    if args.download:
        from engine.config import Config, default_data_root
        from engine.models import ModelManager

        root = args.data_root or default_data_root()
        ModelManager(Config(root).models_dir).download_asr(
            args.download, lambda f, m: print(f"\r{m}", end="")
        )
        print("\nDownloaded.")
        if not args.audio and not args.synthetic:
            return 0
    if not args.audio and not args.synthetic:
        parser.error("give an audio file, or --synthetic SECONDS")
    if args.audio and not args.audio.is_file():
        parser.error(f"audio file not found: {args.audio}")
    from engine.errors import SylvaError

    try:
        report = profile(
            args.audio,
            synthetic_seconds=args.synthetic or 0,
            model=args.model,
            memory_saver=args.memory_saver,
            beam_size=args.beam,
            cpu_threads=args.threads,
            language=args.language,
            data_root=args.data_root,
            run_asr=not args.no_model,
        )
    except SylvaError as error:
        print(f"Cannot profile: {error.message}", file=sys.stderr)
        return 2
    _print(report)
    if args.output:
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nReport written to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
