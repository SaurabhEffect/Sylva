"""Low-RAM logic: reading memory, the RAM guard, what the engine plans to do, first-run defaults."""

import sys

import pytest

from engine import memory_saver
from engine.config import Config
from engine.memory_saver import (
    HEADROOM_MB,
    LOW_RAM_TOTAL_MB,
    apply_first_run_defaults,
    choose_model,
    get_memory_info,
    model_ram_mb,
    plan_runtime,
    recommended_model_for,
    release_memory,
)


class TestReadingMemory:
    def test_reports_plausible_numbers(self):
        info = get_memory_info()
        assert info["total_mb"] > 256 and 0 < info["available_mb"] <= info["total_mb"] and info["rss_mb"] > 10

    @pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
    def test_works_without_psutil(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "psutil", None)
        info = get_memory_info()
        assert info["total_mb"] > 256 and info["available_mb"] > 0 and info["rss_mb"] > 10

    def test_unknown_values_are_none_not_errors(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "psutil", None)
        monkeypatch.setattr(memory_saver, "_fallback_memory", lambda: (None, None))
        monkeypatch.setattr(memory_saver, "_fallback_rss", lambda: None)
        assert get_memory_info() == {"total_mb": None, "available_mb": None, "rss_mb": None}

    def test_release_memory_is_safe(self):
        release_memory()


class TestModelSizes:
    @pytest.mark.parametrize(
        "name,expected",
        [
            ("tiny", 400),
            ("tiny.en", 400),
            ("base", 600),
            ("small", 1100),
            ("medium", 2400),
            ("large-v3", 4000),
            ("large-v2", 4000),
            ("distil-large-v3", 2400),
            ("distil-small.en", 1100),
            ("large-v3-turbo", 2800),
            ("/some/custom/folder", 2400),
        ],
    )
    def test_estimates(self, name, expected):
        assert model_ram_mb(name) == expected

    def test_sizes_grow_with_the_model(self):
        sizes = [model_ram_mb(name) for name in ("tiny", "base", "small", "medium", "large-v3")]
        assert sizes == sorted(sizes) and len(set(sizes)) == 5


class TestRamGuard:
    def test_the_requested_model_is_kept_when_it_fits(self):
        choice = choose_model("small", 3000, ["tiny", "base"])
        assert (choice.name, choice.downgraded, choice.reason, choice.low_ram) == ("small", False, "", False)

    def test_unknown_free_ram_never_blocks(self):
        assert choose_model("medium", None, ["tiny"]).name == "medium"

    def test_boundary_is_inclusive(self):
        assert not choose_model("small", model_ram_mb("small") + HEADROOM_MB, ["tiny"]).downgraded
        assert choose_model("small", model_ram_mb("small") + HEADROOM_MB - 1, ["tiny", "base"]).downgraded

    def test_falls_back_to_the_largest_installed_model_that_fits(self):
        choice = choose_model("medium", 1500, ["tiny", "base", "small"])
        assert (choice.name, choice.requested, choice.downgraded) == ("small", "medium", True)  # 1100 + 350 <= 1500
        assert "1500" in choice.reason and "'small'" in choice.reason
        assert choose_model("medium", 1300, ["tiny", "base", "small"]).name == "base"  # small would need 1450
        assert choose_model("medium", 800, ["tiny", "base", "small"]).name == "tiny"

    def test_never_chooses_a_model_that_is_not_installed(self):
        choice = choose_model("medium", 1500, [])
        assert choice.name == "medium" and not choice.downgraded and choice.low_ram
        assert "download a smaller model" in choice.reason

    def test_never_chooses_a_bigger_model(self):
        assert choose_model("tiny", 100, ["small", "medium"]).name == "tiny"

    def test_nothing_fits_keeps_the_request_and_warns(self):
        choice = choose_model("small", 600, ["tiny", "base"])  # tiny needs 750
        assert choice.name == "small" and choice.low_ram and choice.reason

    def test_the_request_itself_is_ignored_in_the_installed_list(self):
        assert choose_model("medium", 900, ["medium", "tiny"]).name == "tiny"


class TestPlan:
    def info(self, available=3000, total=4096):
        return {"total_mb": total, "available_mb": available, "rss_mb": 80}

    def test_defaults(self):
        plan = plan_runtime(Config(), self.info())
        assert plan["model_size_requested"] == plan["model_size_effective"] == "small"
        assert plan["window_seconds"] == 600 and plan["beam_size_effective"] == 5
        assert plan["memory_saver_active"] is False and plan["warnings"] == []
        assert plan["total_ram_mb"] == 4096 and plan["model_ram_mb"] == 1100

    def test_memory_saver_mode(self):
        config = Config()
        config.memory_saver_mode = True
        plan = plan_runtime(config, self.info())
        assert plan["window_seconds"] == 240 and plan["beam_size_effective"] == 1 and plan["memory_saver_active"]

    def test_the_guard_downgrades_to_an_installed_model(self):
        config = Config()
        config.model_size = "medium"
        plan = plan_runtime(config, self.info(available=1200), installed=["tiny"])
        assert plan["model_size_effective"] == "tiny" and plan["model_downgraded"] and plan["warnings"]

    def test_with_the_guard_off_the_model_is_used_but_a_warning_is_shown(self):
        config = Config()
        config.model_size = "medium"
        config.ram_guard = False
        plan = plan_runtime(config, self.info(available=1200), installed=["tiny"])
        assert plan["model_size_effective"] == "medium" and not plan["model_downgraded"]
        assert any("RAM guard" in warning for warning in plan["warnings"])

    def test_a_custom_model_folder_is_never_swapped(self):
        config = Config()
        config.model_path = "/models/my-whisper"
        plan = plan_runtime(config, self.info(available=100), installed=["tiny"])
        assert plan["model_size_effective"] == "/models/my-whisper" and not plan["model_downgraded"]


class TestFirstRun:
    def test_a_small_machine_starts_in_memory_saver_mode(self, database):
        config = Config()
        result = apply_first_run_defaults(config, database, {"total_mb": 3900, "available_mb": 2000})
        assert result["changes"] == {"memory_saver_mode": True, "model_size": "small"}
        assert config.memory_saver_mode is True
        assert database.get_setting("memory_saver_mode") is not None

    @pytest.mark.parametrize(
        "total,model",
        [(1900, "tiny"), (2600, "tiny"), (3000, "base"), (3400, "base"), (3900, "small"), (6000, "small")],
    )
    def test_the_model_matches_the_machine(self, database, total, model):
        config = Config()
        apply_first_run_defaults(config, database, {"total_mb": total, "available_mb": total // 2})
        assert config.model_size == model

    def test_a_big_machine_keeps_the_defaults(self, database):
        config = Config()
        result = apply_first_run_defaults(config, database, {"total_mb": 16000, "available_mb": 9000})
        assert result["changes"] == {} and config.memory_saver_mode is False

    def test_only_the_very_first_start_changes_settings(self, database):
        config = Config()
        apply_first_run_defaults(config, database, {"total_mb": 3900, "available_mb": 2000})
        config.memory_saver_mode = False  # the user switched it off in Settings
        config.save_to_db(database)
        again = Config()
        again.load_from_db(database)
        assert apply_first_run_defaults(again, database, {"total_mb": 3900, "available_mb": 2000}) is None
        assert again.memory_saver_mode is False

    def test_unknown_ram_changes_nothing(self, database):
        config = Config()
        result = apply_first_run_defaults(config, database, {"total_mb": None, "available_mb": None})
        assert result["changes"] == {}

    def test_threshold_is_just_above_a_6_gb_machine(self):
        assert LOW_RAM_TOTAL_MB >= 6000

    @pytest.mark.parametrize("total,model", [(None, "small"), (1000, "tiny"), (2601, "base"), (3401, "small")])
    def test_recommendation(self, total, model):
        assert recommended_model_for(total) == model
