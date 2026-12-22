"""Audio plumbing: WAV helpers, speech detection, windows, conversion, capture, import, recovery."""

import shutil
import struct
import sys
import time
import uuid
import wave

import numpy as np
import pytest

from engine.audio import capture, chunking, preprocess, vad, wavio
from engine.audio.capture import AudioCapture, recover_orphans
from engine.errors import SylvaError, SylvaErrorCode
from tests.helpers import SAMPLE_RATE, EncoderUnavailable, encode_audio, make_noise, make_speechlike, write_wav


def has_av() -> bool:
    try:
        import av as _av  # noqa: F401

        return True
    except ImportError:
        return False


needs_av = pytest.mark.skipif(not has_av(), reason="PyAV is not installed")


# WAV helpers
class TestWavio:
    def test_info_and_canonical_check(self, tmp_path, stereo_44k_wav):
        good = write_wav(tmp_path / "good.wav", make_speechlike(1))
        info = wavio.wav_info(good)
        assert info["rate"] == 16000 and info["channels"] == 1 and info["width"] == 2
        assert info["duration_seconds"] == pytest.approx(1.0)
        assert wavio.is_canonical(good)
        assert not wavio.is_canonical(stereo_44k_wav)

    @pytest.mark.parametrize("content", [b"", b"RIFF", b"not a wav file at all" * 10])
    def test_garbage_is_not_a_wav(self, tmp_path, content):
        path = tmp_path / "bad.wav"
        path.write_bytes(content)
        assert wavio.wav_info(path) is None
        assert not wavio.is_canonical(path)

    def test_missing_file(self, tmp_path):
        assert wavio.wav_info(tmp_path / "nope.wav") is None

    def test_iter_pcm16_streams_in_blocks(self, tmp_path):
        path = write_wav(tmp_path / "a.wav", np.arange(10_000, dtype="<i2"))
        blocks = list(wavio.iter_pcm16(path, block_frames=4096))
        assert [len(b) for b in blocks] == [4096, 4096, 1808]
        assert np.array_equal(np.concatenate(blocks), np.arange(10_000, dtype="<i2"))

    def test_read_window_returns_scaled_floats_and_clamps(self, tmp_path):
        samples = np.full(SAMPLE_RATE * 2, 16384, dtype="<i2")
        path = write_wav(tmp_path / "a.wav", samples)
        window = wavio.read_window(path, 0.5, 1.0)
        assert window.dtype == np.float32 and len(window) == SAMPLE_RATE // 2
        assert window[0] == pytest.approx(0.5)
        assert len(wavio.read_window(path, 1.5, 99.0)) == SAMPLE_RATE // 2
        assert len(wavio.read_window(path, 5.0, 6.0)) == 0
        assert len(wavio.read_window(path, -3.0, 0.1)) == int(0.1 * SAMPLE_RATE)

    def test_writer_keeps_a_readable_header_while_recording(self, tmp_path):
        path = tmp_path / "live.wav"
        writer = wavio.WavWriter(path, patch_every_s=0.5)
        writer.write(make_speechlike(1).tobytes())  # crosses the patch interval
        writer._file.flush()
        with wave.open(str(path), "rb") as reader:  # still open: header was already patched
            assert reader.getnframes() == SAMPLE_RATE
        writer.close()
        assert wavio.wav_info(path)["duration_seconds"] == pytest.approx(1.0)
        assert writer.seconds == pytest.approx(1.0)

    def test_writer_as_context_manager_and_closed_writer(self, tmp_path):
        with wavio.WavWriter(tmp_path / "c.wav") as writer:
            writer.write(b"\x00\x00" * 160)
        with pytest.raises(ValueError):
            writer.write(b"\x00\x00")
        writer.close()  # closing twice is harmless
        assert wavio.wav_info(tmp_path / "c.wav")["frames"] == 160

    def test_a_crashed_recording_can_be_repaired(self, tmp_path):
        path = tmp_path / "crash.wav"
        writer = wavio.WavWriter(path, patch_every_s=2.0)
        writer.write(make_speechlike(2.0).tobytes())
        writer.write(make_speechlike(1.0).tobytes())
        writer._file.flush()
        crashed = tmp_path / "crashed-copy.wav"
        shutil.copyfile(path, crashed)
        writer.close()
        assert wavio.wav_info(crashed)["duration_seconds"] == pytest.approx(2.0)
        assert wavio.repair_wav_header(crashed) == pytest.approx(3.0)
        assert wavio.wav_info(crashed)["duration_seconds"] == pytest.approx(3.0)

    def test_a_file_with_an_unwritten_header_is_repaired(self, tmp_path):
        path = tmp_path / "zero.wav"
        with open(path, "wb") as handle:
            handle.write(
                b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
            )
            handle.write(b"data" + struct.pack("<I", 0))
            handle.write(make_speechlike(2.0).tobytes())
        assert wavio.repair_wav_header(path) == pytest.approx(2.0)

    def test_repair_leaves_other_files_alone(self, tmp_path):
        other = tmp_path / "other.wav"
        other.write_bytes(b"this is not a wav" * 20)
        before = other.read_bytes()
        assert wavio.repair_wav_header(other) is None
        assert other.read_bytes() == before
        assert wavio.repair_wav_header(tmp_path / "missing.wav") is None


class TestVad:
    def test_frame_energies_cover_the_file(self, speech_wav):
        energies, frame_seconds = vad.frame_energies(speech_wav)
        assert frame_seconds == pytest.approx(0.03)
        assert len(energies) * frame_seconds == pytest.approx(57.0, abs=0.05)
        assert energies[100:200].mean() > 1000
        assert energies[:20].mean() < 100

    def test_threshold_is_none_for_silence_and_noise(self, silent_wav, tmp_path):
        assert vad.speech_threshold(vad.frame_energies(silent_wav)[0]) is None
        hiss = write_wav(tmp_path / "hiss.wav", make_noise(5, amplitude=40))
        assert vad.speech_threshold(vad.frame_energies(hiss)[0]) is None
        assert vad.speech_threshold(np.zeros(0, dtype=np.float32)) is None

    def test_continuous_talking_is_not_mistaken_for_silence(self, stereo_44k_wav):
        energies = np.full(2000, 1800.0, dtype=np.float32) + np.random.default_rng(3).normal(0, 100, 2000).astype(
            np.float32
        )
        threshold = vad.speech_threshold(energies)
        assert threshold is not None and threshold < 1000
        regions = vad.regions_from_energies(energies, 0.03, threshold)
        assert regions == [(0.0, pytest.approx(60.0))]

    def test_threshold_has_a_floor(self):
        energies = np.array([5.0] * 50 + [4000.0] * 50, dtype=np.float32)
        assert vad.speech_threshold(energies) >= vad.THRESHOLD_FLOOR

    def test_regions_on_a_realistic_file(self, speech_wav):
        result = vad.detect_speech(speech_wav)
        assert result["threshold"] is not None
        assert len(result["regions"]) == 3
        (a0, a1), (b0, b1), (c0, c1) = result["regions"]
        assert a0 == pytest.approx(0.75, abs=0.1) and a1 == pytest.approx(7.25, abs=0.1)
        assert b0 == pytest.approx(7.75, abs=0.1) and b1 == pytest.approx(13.25, abs=0.1)
        assert c0 == pytest.approx(42.75, abs=0.1) and c1 == pytest.approx(55.25, abs=0.1)
        assert result["duration_seconds"] == pytest.approx(57.0, abs=0.05)

    def test_silence_has_no_regions(self, silent_wav):
        result = vad.detect_speech(silent_wav)
        assert result["regions"] == [] and result["threshold"] is None

    def test_region_rules(self):
        energies = np.zeros(200, dtype=np.float32)
        energies[10:20] = 500
        energies[25:30] = 500
        energies[100:103] = 500
        regions = vad.regions_from_energies(energies, 0.03, 200.0, min_speech_s=0.25, merge_gap_s=0.7, pad_s=0.0)
        assert regions == [(pytest.approx(0.3), pytest.approx(0.9))]

    def test_regions_stay_inside_the_file(self):
        energies = np.full(40, 900, dtype=np.float32)
        [(start, end)] = vad.regions_from_energies(energies, 0.03, 200.0, pad_s=1.0)
        assert start == 0.0 and end == pytest.approx(1.2)

    def test_progress_and_cancel(self, speech_wav):
        seen = []
        vad.detect_speech(speech_wav, progress=seen.append)
        assert seen == sorted(seen) and seen[-1] == pytest.approx(1.0)
        calls = {"n": 0}

        def stop_now():
            calls["n"] += 1
            return True

        result = vad.detect_speech(speech_wav, cancelled=stop_now)
        assert calls["n"] == 1 and result["duration_seconds"] == 0

    def test_legacy_helpers(self, speech_wav, silent_wav):
        chunks = vad.speech_segments(speech_wav, max_chunk_seconds=4)
        assert chunks and all(c["end"] - c["start"] <= 4.0001 for c in chunks)
        assert vad.speech_segments(silent_wav) == []
        assert vad.detect_voice_activity_segments(speech_wav)
        assert vad.split_long([(0, 10)], 4) == [{"start": 0, "end": 4}, {"start": 4, "end": 8}, {"start": 8, "end": 10}]
        assert vad._energy_segments([0] * 16000) == []
        loud = (np.sin(np.arange(16000) / 5) * 3000).astype("<i2")
        assert vad._energy_segments(loud)


# Speech windows
class TestChunking:
    def test_no_regions_no_windows(self):
        assert chunking.plan_windows([], 240) == []

    def test_window_must_be_reasonable(self):
        with pytest.raises(ValueError):
            chunking.plan_windows([(0, 10)], 2)

    def test_long_silences_are_skipped(self):
        regions = [(0.75, 7.25), (7.75, 13.25), (42.75, 55.25)]
        assert chunking.plan_windows(regions, 240) == [(0.75, 13.25), (42.75, 55.25)]

    def test_short_gaps_are_kept_inside_a_window(self):
        assert chunking.plan_windows([(0, 5), (7, 10)], 240) == [(0, 10)]

    def test_windows_never_exceed_the_limit_and_cover_everything(self):
        windows = chunking.plan_windows([(0.0, 1000.0)], 240)
        assert all(end - start <= 240 + 1e-6 for start, end in windows)
        assert windows[0][0] == 0.0 and windows[-1][1] == 1000.0
        assert all(a[1] == b[0] for a, b in zip(windows, windows[1:]))

    def test_cuts_land_on_the_quietest_frame_near_the_end_of_the_window(self):
        frame = 0.03
        energies = np.full(int(100 / frame), 1000.0, dtype=np.float32)
        quiet_at = 27.0  # inside the last quarter (22.5 - 30 s) of a 30 s window
        energies[int(quiet_at / frame)] = 1.0
        [(s1, e1), (s2, e2)] = chunking.plan_windows([(0.0, 40.0)], 30, energies, frame)
        assert s1 == 0.0 and e1 == pytest.approx(quiet_at, abs=0.05)
        assert s2 == e1 and e2 == 40.0

    @pytest.mark.parametrize("total", [31.0, 35.0, 61.0, 60.5, 123.4])
    def test_windows_are_not_tiny(self, total):
        windows = chunking.plan_windows([(0.0, total)], 30)
        assert windows[0][0] == 0.0 and windows[-1][1] == total
        for start, end in windows:
            assert chunking.MIN_WINDOW_S <= end - start <= 30 + 1e-6


class TestPreparingAudio:
    def test_supported_formats(self):
        for ext in (".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".webm"):
            assert ext in preprocess.SUPPORTED_EXTENSIONS

    def test_probe_a_wav(self, stereo_44k_wav):
        info = preprocess.probe_audio(stereo_44k_wav)
        assert info["sample_rate"] == 44100 and info["channels"] == 2 and info["format"] == "wav"
        assert info["duration_seconds"] == pytest.approx(3.0)

    def test_canonical_wav_is_copied(self, tmp_path):
        source = write_wav(tmp_path / "in.wav", make_speechlike(2))
        seen = []
        result = preprocess.prepare_audio(source, tmp_path / "out" / "x.wav", progress=seen.append)
        assert wavio.is_canonical(result["path"])
        assert result["duration_seconds"] == pytest.approx(2.0)
        assert seen and seen[-1] == 1.0 and seen == sorted(seen)
        assert not list((tmp_path / "out").glob("*.partial"))

    @needs_av
    def test_stereo_44k_is_converted_to_16k_mono(self, stereo_44k_wav, tmp_path):
        seen = []
        result = preprocess.prepare_audio(stereo_44k_wav, tmp_path / "o.wav", progress=seen.append)
        info = wavio.wav_info(result["path"])
        assert (info["rate"], info["channels"], info["width"]) == (16000, 1, 2)
        assert info["duration_seconds"] == pytest.approx(3.0, abs=0.05)
        assert seen == sorted(seen)
        samples = np.frombuffer(wave.open(str(tmp_path / "o.wav")).readframes(16000), dtype="<i2")
        assert np.abs(samples).max() > 1000  # not silence

    REAL_FORMATS = [
        ("flac", "flac", 16000, None),
        ("mp3", "libmp3lame", 44100, None),
        ("m4a", "aac", 44100, None),
        ("mp4", "aac", 44100, None),
        ("aac", "aac", 44100, "adts"),
        ("ogg", "libopus", 48000, None),
        ("opus", "libopus", 48000, None),
        ("webm", "libopus", 48000, None),
        ("aiff", "pcm_s16be", 44100, None),
    ]

    @needs_av
    @pytest.mark.parametrize("extension,codec,rate,container", REAL_FORMATS, ids=[case[0] for case in REAL_FORMATS])
    def test_real_compressed_files_become_16k_mono_wav(self, tmp_path, extension, codec, rate, container):
        try:
            source = encode_audio(tmp_path / f"clip.{extension}", codec, rate, seconds=2.0, container=container)
        except EncoderUnavailable as error:
            pytest.skip(f"this PyAV build cannot write {extension}: {error}")
        info = preprocess.probe_audio(source)
        assert info["duration_seconds"] == pytest.approx(2.0, abs=0.3 if container == "adts" else 0.1)
        result = preprocess.prepare_audio(source, tmp_path / "out.wav")
        assert wavio.is_canonical(result["path"])
        assert result["duration_seconds"] == pytest.approx(2.0, abs=0.1)
        with wave.open(str(result["path"])) as handle:
            samples = np.frombuffer(handle.readframes(16000), dtype="<i2")
        assert np.abs(samples).max() > 500, "the decoded file is silent"

    @needs_av
    def test_a_corrupt_compressed_file_is_a_clear_error(self, tmp_path):
        bad = tmp_path / "bad.mp3"
        bad.write_bytes(b"\x00\x01garbage" * 500)
        with pytest.raises(SylvaError) as caught:
            preprocess.prepare_audio(bad, tmp_path / "o.wav")
        assert caught.value.code == SylvaErrorCode.AUDIO_FORMAT_INVALID
        assert not (tmp_path / "o.wav").exists()
        assert not list(tmp_path.glob("*.partial"))

    @needs_av
    def test_cancelling_removes_the_partial_file(self, stereo_44k_wav, tmp_path):
        with pytest.raises(BaseException):
            preprocess.prepare_audio(stereo_44k_wav, tmp_path / "o.wav", cancelled=lambda: True)
        assert not (tmp_path / "o.wav").exists()
        assert not list(tmp_path.glob("*.partial"))

    def test_without_pyav_other_formats_explain_what_to_install(self, tmp_path, monkeypatch):
        monkeypatch.setitem(sys.modules, "av", None)
        song = tmp_path / "song.mp3"
        song.write_bytes(b"ID3" + b"\x00" * 100)
        with pytest.raises(SylvaError) as caught:
            preprocess.probe_audio(song)
        assert caught.value.code == SylvaErrorCode.NOT_AVAILABLE
        assert "engine[asr]" in caught.value.details["install"]

    def test_legacy_function_still_works(self, tmp_path):
        source = write_wav(tmp_path / "in.wav", make_speechlike(1))
        result = preprocess.preprocess_wav(source, tmp_path / "legacy.wav")
        assert wavio.is_canonical(tmp_path / "legacy.wav")
        assert result["duration_seconds"] == pytest.approx(1.0)


class TestCapture:
    def test_devices(self, fake_sounddevice):
        assert AudioCapture.list_input_devices() == [
            {"index": 1, "name": "USB Microphone", "channels": 1, "default": True}
        ]
        assert AudioCapture.resolve_device(None) is None
        assert AudioCapture.resolve_device("usb") == 1
        assert AudioCapture.resolve_device("1") == 1
        for bad in ("9", "no such microphone"):
            with pytest.raises(SylvaError) as caught:
                AudioCapture.resolve_device(bad)
            assert caught.value.code == SylvaErrorCode.INVALID_ARGUMENT

    def test_no_sounddevice_means_no_devices_and_a_helpful_error(self, tmp_path, monkeypatch):
        monkeypatch.setitem(sys.modules, "sounddevice", None)
        assert AudioCapture.list_input_devices() == []
        with pytest.raises(SylvaError) as caught:
            AudioCapture(tmp_path).start()
        assert caught.value.code == SylvaErrorCode.MICROPHONE_NOT_AVAILABLE
        assert "engine[audio]" in caught.value.details["install"]

    def test_record_and_stop(self, tmp_path, fake_sounddevice):
        recorder = AudioCapture(tmp_path / "raw")
        started = recorder.start(recording_id="abc")
        assert started["id"] == "abc" and started["sample_rate"] == 16000
        time.sleep(0.15)
        status = recorder.status()
        assert status["active"] and status["elapsed_seconds"] > 0 and 0 <= status["level"] <= 1
        result = recorder.stop()
        assert not recorder.active and recorder.status() == {"active": False}
        info = wavio.wav_info(result["path"])
        assert wavio.is_canonical(result["path"])
        assert info["duration_seconds"] == pytest.approx(result["duration_seconds"], abs=0.01)
        assert result["duration_seconds"] > 0.5
        assert "warning" not in result

    def test_only_one_recording_at_a_time(self, tmp_path, fake_sounddevice):
        recorder = AudioCapture(tmp_path)
        recorder.start()
        try:
            with pytest.raises(SylvaError) as caught:
                recorder.start()
            assert caught.value.code == SylvaErrorCode.BUSY
        finally:
            recorder.cancel()

    def test_stopping_without_a_recording(self, tmp_path, fake_sounddevice):
        with pytest.raises(SylvaError) as caught:
            AudioCapture(tmp_path).stop()
        assert caught.value.code == SylvaErrorCode.NOT_FOUND
        assert AudioCapture(tmp_path).cancel() is False

    def test_cancel_deletes_the_file(self, tmp_path, fake_sounddevice):
        recorder = AudioCapture(tmp_path)
        recorder.start(recording_id="gone")
        time.sleep(0.05)
        assert recorder.cancel() is True
        assert not (tmp_path / "gone.wav").exists()

    def test_falls_back_to_the_microphones_own_rate(self, tmp_path, fake_sounddevice, monkeypatch):
        monkeypatch.setattr(type(fake_sounddevice), "fail_at_16k", True)
        recorder = AudioCapture(tmp_path)
        started = recorder.start()
        assert started["sample_rate"] == 48000
        time.sleep(0.1)
        result = recorder.stop()
        assert wavio.wav_info(result["path"])["rate"] == 48000
        assert result["sample_rate"] == 48000

    def test_no_audio_is_an_error_and_leaves_no_file(self, tmp_path, fake_sounddevice, monkeypatch):
        class Silent(fake_sounddevice.RawInputStream):
            def start(self):
                pass

        monkeypatch.setattr(fake_sounddevice, "RawInputStream", Silent)
        recorder = AudioCapture(tmp_path)
        recorder.start(recording_id="empty")
        with pytest.raises(SylvaError) as caught:
            recorder.stop()
        assert caught.value.code == SylvaErrorCode.RECORDING_FAILED
        assert not (tmp_path / "empty.wav").exists()

    def test_a_microphone_that_cannot_be_opened(self, tmp_path, fake_sounddevice, monkeypatch):
        def broken(*args, **kwargs):
            raise RuntimeError("device busy")

        monkeypatch.setattr(fake_sounddevice, "RawInputStream", broken)
        with pytest.raises(SylvaError) as caught:
            AudioCapture(tmp_path).start()
        assert caught.value.code == SylvaErrorCode.MICROPHONE_NOT_AVAILABLE
        assert "device busy" in caught.value.message

    def test_a_low_disk_refuses_to_start(self, tmp_path, fake_sounddevice, monkeypatch):
        monkeypatch.setattr(capture, "free_space_mb", lambda path: 50)
        with pytest.raises(SylvaError) as caught:
            AudioCapture(tmp_path).start()
        assert caught.value.code == SylvaErrorCode.DISK_FULL

    def test_slow_disk_drops_blocks_instead_of_growing_without_bound(self, tmp_path, fake_sounddevice, monkeypatch):
        monkeypatch.setattr(capture, "QUEUE_BLOCKS", 2)
        recorder = AudioCapture(tmp_path)
        original = wavio.WavWriter.write

        def slow(self, pcm):
            time.sleep(0.05)
            original(self, pcm)

        monkeypatch.setattr(wavio.WavWriter, "write", slow)
        recorder.start()
        time.sleep(0.4)
        status = recorder.status()
        result = recorder.stop()
        assert status.get("dropped_blocks", 0) > 0
        assert "too busy" in result["warning"]


class TestImport:
    def test_wav_is_copied_unchanged(self, tmp_path):
        source = write_wav(tmp_path / "in" / "talk.wav", make_speechlike(2))
        recorder = AudioCapture(tmp_path / "raw")
        result = recorder.import_audio(source, recording_id="abc")
        assert result["id"] == "abc" and result["path"].endswith("abc.wav")
        assert (tmp_path / "raw" / "abc.wav").read_bytes() == source.read_bytes()
        assert source.exists()
        assert result["duration_seconds"] == pytest.approx(2.0)

    def test_move_instead_of_copy(self, tmp_path):
        source = write_wav(tmp_path / "up" / "x.wav", make_speechlike(1))
        result = AudioCapture(tmp_path / "raw").import_audio(source, move=True)
        assert not source.exists() and (tmp_path / "raw").joinpath(f"{result['id']}.wav").exists()

    def test_ids_are_unique_by_default(self, tmp_path):
        source = write_wav(tmp_path / "in.wav", make_speechlike(1))
        recorder = AudioCapture(tmp_path / "raw")
        assert recorder.import_audio(source)["id"] != recorder.import_audio(source)["id"]

    def test_extension_allow_list(self, tmp_path):
        evil = tmp_path / "script.exe"
        evil.write_bytes(b"MZ")
        with pytest.raises(SylvaError) as caught:
            AudioCapture(tmp_path / "raw").import_audio(evil)
        assert caught.value.code == SylvaErrorCode.AUDIO_FORMAT_INVALID
        assert not (tmp_path / "raw").exists() or not list((tmp_path / "raw").iterdir())

    def test_missing_file(self, tmp_path):
        with pytest.raises(SylvaError) as caught:
            AudioCapture(tmp_path / "raw").import_audio(tmp_path / "ghost.wav")
        assert caught.value.code == SylvaErrorCode.NOT_FOUND

    def test_legacy_import_wav(self, tmp_path):
        source = write_wav(tmp_path / "in.wav", make_speechlike(1))
        result = AudioCapture(tmp_path / "raw").import_wav(source)
        assert set(result) >= {"id", "path", "duration_seconds", "sample_rate"}
        assert (tmp_path / "raw").joinpath(f"{result['id']}.wav").read_bytes() == source.read_bytes()

    def test_import_wav_rejects_other_formats(self, tmp_path):
        mp3 = tmp_path / "a.mp3"
        mp3.write_bytes(b"x")
        with pytest.raises(SylvaError):
            AudioCapture(tmp_path / "raw").import_wav(mp3)
        broken = tmp_path / "broken.wav"
        broken.write_bytes(b"RIFFxxxx")
        with pytest.raises(SylvaError):
            AudioCapture(tmp_path / "raw").import_wav(broken)


class TestOrphanRecovery:
    def make_crashed(self, folder, name, seconds):
        path = folder / f"{name}.wav"
        folder.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(
                b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
            )
            handle.write(b"data" + struct.pack("<I", 0))
            handle.write(make_speechlike(seconds).tobytes())
        return path

    def test_interrupted_recordings_are_found_and_repaired(self, tmp_path):
        raw = tmp_path / "raw"
        lost = str(uuid.uuid4())
        known = str(uuid.uuid4())
        short = str(uuid.uuid4())
        self.make_crashed(raw, lost, 5)
        self.make_crashed(raw, known, 5)
        self.make_crashed(raw, short, 0.3)
        (raw / "my-own-file.wav").write_bytes(b"x")
        found = recover_orphans(raw, {known})
        assert [item["id"] for item in found] == [lost]
        assert found[0]["duration_seconds"] == pytest.approx(5.0)
        assert wavio.wav_info(raw / f"{lost}.wav")["duration_seconds"] == pytest.approx(5.0)
        assert (raw / f"{short}.wav").exists()  # short files are not deleted, just ignored

    def test_missing_folder(self, tmp_path):
        assert recover_orphans(tmp_path / "nothing", set()) == []
