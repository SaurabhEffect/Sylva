"""Settings: validation, persistence and the low-RAM derived values."""

import sqlite3

import pytest

from engine.config import DEFAULTS, Config, validate_setting


class TestDefaults:
    def test_defaults_round_trip(self):
        config = Config()
        assert config.to_dict().keys() == DEFAULTS.keys()
        assert config.model_size == "small"
        assert config.keep_raw_audio and config.keep_processed_audio

    def test_directories_are_derived_from_data_root(self, tmp_path):
        config = Config(tmp_path / "root")
        assert config.raw_audio_dir == tmp_path / "root" / "audio" / "raw"
        assert config.database_path.parent.name == "db"
        config.ensure_directories()
        for folder in (
            config.raw_audio_dir,
            config.processed_audio_dir,
            config.backups_dir,
            config.models_dir,
            config.logs_dir,
        ):
            assert folder.is_dir()

    def test_constructing_a_config_creates_nothing(self, tmp_path):
        Config(tmp_path / "nothing")
        assert not (tmp_path / "nothing").exists()


class TestValidation:
    @pytest.mark.parametrize(
        "key,value",
        [
            ("beam_size", 0),
            ("beam_size", 99),
            ("beam_size", "five"),
            ("cpu_threads", -1),
            ("device", "tpu"),
            ("compute_type", "int3"),
            ("language", "english-us"),
            ("idle_unload_seconds", -5),
            ("rephrase_enabled", "maybe"),
        ],
    )
    def test_bad_values_are_rejected(self, key, value):
        with pytest.raises(ValueError):
            validate_setting(key, value, strict=True)

    def test_strict_apply_changes_nothing_on_error(self):
        config = Config()
        with pytest.raises(ValueError):
            config.apply({"beam_size": 3, "device": "tpu"}, strict=True)
        assert config.beam_size == 5

    def test_unknown_key_rejected_in_strict_mode_only(self):
        config = Config()
        with pytest.raises(ValueError):
            config.apply({"nonsense": 1}, strict=True)
        assert config.apply({"nonsense": 1}) == []

    def test_cannot_discard_both_audio_copies(self):
        config = Config()
        with pytest.raises(ValueError):
            config.apply({"keep_raw_audio": False, "keep_processed_audio": False}, strict=True)
        assert config.keep_raw_audio and config.keep_processed_audio

    def test_legacy_keys_are_ignored(self):
        assert Config().apply({"denoising": True, "auto_detect_language": True}, strict=True) == []

    def test_booleans_accept_stored_strings(self):
        config = Config()
        config.apply({"memory_saver_mode": "true", "filler_detection": "false"})
        assert config.memory_saver_mode is True and config.filler_detection is False

    def test_returns_only_changed_keys(self):
        config = Config()
        assert config.apply({"beam_size": 5, "language": "hi"}, strict=True) == ["language"]

    def test_language_and_model_path_empty_means_none(self, tmp_path):
        config = Config()
        config.apply({"language": "hi", "model_path": str(tmp_path)}, strict=True)
        assert config.model_path == str(tmp_path)
        config.apply({"language": "", "model_path": ""}, strict=True)
        assert config.language is None and config.model_path is None
        assert config.to_dict()["language"] == ""

    def test_model_path_must_exist_or_look_like_a_repository(self, tmp_path):
        config = Config()
        with pytest.raises(ValueError):
            config.apply({"model_path": str(tmp_path / "missing-folder")}, strict=True)
        config.apply({"model_path": "Systran/faster-whisper-small"}, strict=True)
        assert config.model_path == "Systran/faster-whisper-small"


class TestPersistence:
    def test_save_and_load_through_the_database(self, database):
        config = Config()
        config.apply({"model_size": "base", "beam_size": 2, "memory_saver_mode": True}, strict=True)
        config.save_to_db(database)
        other = Config()
        other.load_from_db(database)
        assert (other.model_size, other.beam_size, other.memory_saver_mode) == ("base", 2, True)

    def test_works_with_a_plain_sqlite_connection(self, tmp_path):
        connection = sqlite3.connect(":memory:")
        connection.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        config = Config()
        config.apply({"model_size": "tiny"}, strict=True)
        config.save_to_db(connection)
        other = Config()
        other.load_from_db(connection)
        assert other.model_size == "tiny"

    def test_bad_saved_values_never_block_start_up(self, database):
        database.set_setting("beam_size", "banana")
        database.set_setting("model_size", "base")
        config = Config()
        config.load_from_db(database)
        assert config.beam_size == 5 and config.model_size == "base"


class TestLowRamDerivedValues:
    def test_memory_saver_uses_small_windows_greedy_decoding_and_unloads(self):
        config = Config()
        config.memory_saver_mode = True
        assert config.window_seconds == 240
        assert config.effective_beam_size == 1
        assert config.unload_after_job is True
        assert 1 <= config.effective_cpu_threads <= 2

    def test_normal_mode(self):
        config = Config()
        assert config.window_seconds == 600
        assert config.effective_beam_size == config.beam_size
        assert config.unload_after_job is False

    def test_zero_idle_timeout_means_unload_after_every_job(self):
        config = Config()
        config.idle_unload_seconds = 0
        assert config.unload_after_job is True

    def test_explicit_thread_count_is_respected(self):
        config = Config()
        config.cpu_threads = 3
        assert config.effective_cpu_threads == 3
