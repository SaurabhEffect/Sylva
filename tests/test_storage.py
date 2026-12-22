"""SQLite storage: recordings, transcripts, tags, settings, statistics, backups."""

import sqlite3
import threading

import pytest

from engine.errors import SylvaError, SylvaErrorCode
from engine.storage import files
from engine.storage.db import Database
from engine.storage.search import search_transcripts
from tests.helpers import make_speechlike, write_wav


def add(db, rec_id="rec1", **extra):
    row = {"id": rec_id, "duration_seconds": 10, "raw_audio_path": f"{rec_id}.wav", "sample_rate": 16000}
    row.update(extra)
    return db.add_recording(row)


class TestRecordings:
    def test_round_trip(self, database):
        add(database, language="hi", device_info={"source": "import", "original_name": "talk.m4a"})
        item = database.get_recording("rec1")
        assert item["duration_seconds"] == 10
        assert item["language"] == "hi"
        assert item["status"] == "recorded"
        assert item["source"] == "import" and item["original_name"] == "talk.m4a"
        assert item["filename"] == "rec1.wav"
        assert item["tags"] == []

    def test_old_call_style_still_works(self, database):
        rec_id = database.add_recording("legacy.wav", 12.5, "en")
        assert database.get_recording(rec_id)["duration_seconds"] == 12.5

    def test_unknown_recording_is_none(self, database):
        assert database.get_recording("nope") is None
        assert database.delete_recording("nope") is None

    def test_duplicate_id_is_an_error(self, database):
        add(database)
        with pytest.raises(sqlite3.IntegrityError):
            add(database)

    def test_invalid_status_is_rejected_by_the_schema(self, database):
        with pytest.raises(sqlite3.IntegrityError):
            add(database, status="exploded")

    def test_update_ignores_unknown_columns(self, database):
        add(database)
        database.update_recording("rec1", status="done", language="en", id="hijack", nonsense=1)
        item = database.get_recording("rec1")
        assert item["status"] == "done" and item["language"] == "en" and item["id"] == "rec1"

    def test_listing_is_newest_first_and_paginated(self, database):
        for index in range(5):
            add(database, f"r{index}", created_at=f"2026-01-0{index + 1}T10:00:00+00:00")
        assert [r["id"] for r in database.list_recordings()] == ["r4", "r3", "r2", "r1", "r0"]
        assert [r["id"] for r in database.list_recordings(limit=2, offset=1)] == ["r3", "r2"]
        assert database.count_recordings() == 5

    def test_filter_by_status_and_tag(self, database):
        add(database, "a")
        add(database, "b", status="done")
        database.tag_recording("b", "work")
        assert [r["id"] for r in database.list_recordings(status="done")] == ["b"]
        assert [r["id"] for r in database.list_recordings(tag="work")] == ["b"]
        assert database.count_recordings(tag="work", status="recorded") == 0

    def test_preview_prefers_the_clean_transcript(self, database):
        add(database)
        database.add_transcript("rec1", "um hello there", [], "m", "en", "raw")
        assert database.list_recordings()[0]["preview"] == "um hello there"
        database.add_transcript("rec1", "hello there", [], "m", "en", "clean")
        assert database.list_recordings()[0]["preview"] == "hello there"

    def test_preview_is_short(self, database):
        add(database)
        database.add_transcript("rec1", "word " * 5000, [], "m", "en", "clean")
        assert len(database.list_recordings()[0]["preview"]) <= 300

    def test_interrupted_jobs_are_released_at_start_up(self, database):
        add(database, "p", status="processing")
        add(database, "q", status="queued")
        assert database.recover_interrupted() == 1
        assert database.get_recording("p")["status"] == "failed"
        assert "interrupted" in database.get_recording("p")["error"].lower()
        assert database.get_recording("q")["status"] == "recorded"


class TestTranscripts:
    def test_tiers_segments_and_annotations(self, database):
        add(database)
        segments = [
            {"start": 0.0, "end": 1.25, "text": "um hello", "confidence": -0.3},
            {"start": 1.25, "end": 2.0, "text": "world"},
        ]
        raw = database.add_transcript("rec1", "um hello world", segments, "fake", "en", "raw")
        database.add_annotations(
            raw,
            [{"start_ms": 0, "end_ms": 200, "text": "um", "type": "um", "segment": 0, "start_char": 0, "end_char": 2}],
            [
                {
                    "start_ms": 300,
                    "end_ms": 500,
                    "text": "hello hello",
                    "type": "word_repeat",
                    "segment": 0,
                    "start_char": 3,
                    "end_char": 8,
                }
            ],
        )
        database.add_transcript("rec1", "hello world", [], "fake", "en", "clean")
        result = database.get_transcripts("rec1")
        assert set(result.keys()) == {"raw", "clean"}
        assert result["raw"]["segments"][0]["end_ms"] == 1250
        assert result["raw"]["segments"][1]["confidence"] is None
        assert result["raw"]["fillers"][0]["filler_text"] == "um"
        assert result["raw"]["fillers"][0]["seg_index"] == 0
        assert result["raw"]["stammers"][0]["pattern_type"] == "word_repeat"
        assert result["clean"]["fillers"] == []

    def test_text_is_normalised_to_nfc(self, database):
        add(database)
        database.add_transcript("rec1", "bá", [], "m", "en", "raw")
        assert database.get_transcripts("rec1")["raw"]["text"] == "bá"

    def test_unknown_tier_is_rejected(self, database):
        add(database)
        with pytest.raises(ValueError):
            database.add_transcript("rec1", "x", [], "m", "en", "shiny")

    def test_old_call_style(self, database):
        add(database)
        database.add_transcript("rec1", "clean", "hello")
        assert database.get_transcripts("rec1")["clean"]["text"] == "hello"

    def test_transcript_needs_an_existing_recording(self, database):
        with pytest.raises(sqlite3.IntegrityError):
            database.add_transcript("ghost", "x", [], "m", "en", "raw")

    def test_clear_removes_everything_for_a_recording(self, database):
        add(database)
        tid = database.add_transcript(
            "rec1", "hello world", [{"start": 0, "end": 1, "text": "hello world"}], "m", "en", "raw"
        )
        database.add_annotations(tid, [{"start_ms": 0, "end_ms": 1, "text": "um", "type": "um"}], [])
        assert database.clear_transcripts("rec1") == 1
        assert database.get_transcripts("rec1") == {}
        counts = [
            database.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("transcript_segments", "filler_annotations", "transcript_search_docsize")
        ]
        assert counts == [0, 0, 0]

    def test_a_failed_transaction_leaves_nothing_behind(self, database):
        add(database)
        with pytest.raises(RuntimeError):
            with database.transaction():
                database.add_transcript("rec1", "half written", [], "m", "en", "raw")
                raise RuntimeError("boom")
        assert database.get_transcripts("rec1") == {}
        assert search_transcripts(database.connection, "half") == []

    def test_transactions_nest(self, database):
        with database.transaction():
            add(database, "x")
            with database.transaction():
                add(database, "y")
        assert database.count_recordings() == 2


class TestDelete:
    def test_delete_cascades_and_returns_the_row(self, database):
        add(database, processed_audio_path="p.wav")
        tid = database.add_transcript(
            "rec1", "hello world", [{"start": 0, "end": 1, "text": "hello world"}], "m", "en", "raw"
        )
        database.add_annotations(
            tid,
            [{"start_ms": 0, "end_ms": 1, "text": "um", "type": "um"}],
            [{"start_ms": 0, "end_ms": 1, "text": "a a", "type": "word_repeat"}],
        )
        database.tag_recording("rec1", "work")
        deleted = database.delete_recording("rec1")
        assert deleted["processed_audio_path"] == "p.wav"
        for table in (
            "recordings",
            "transcripts",
            "transcript_segments",
            "filler_annotations",
            "stammer_annotations",
            "recording_tags",
        ):
            assert database.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
        assert search_transcripts(database.connection, "hello") == []

    def test_unused_tags_disappear_with_their_last_recording(self, database):
        add(database, "a")
        add(database, "b")
        database.tag_recording("a", "shared")
        database.tag_recording("b", "shared")
        database.tag_recording("a", "only-a")
        database.delete_recording("a")
        assert database.list_tags() == ["shared"]


class TestTags:
    def test_tagging_is_idempotent_and_listed_sorted(self, database):
        add(database)
        for name in ("zeta", "alpha", "alpha"):
            database.tag_recording("rec1", name)
        assert database.get_recording("rec1")["tags"] == ["alpha", "zeta"]
        assert database.list_tags() == ["alpha", "zeta"]

    def test_whitespace_is_normalised(self, database):
        add(database)
        database.tag_recording("rec1", "  team   sync ")
        assert database.list_tags() == ["team sync"]

    @pytest.mark.parametrize("bad", ["", "   ", "x" * 41])
    def test_bad_names(self, database, bad):
        add(database)
        with pytest.raises(ValueError):
            database.tag_recording("rec1", bad)

    def test_hindi_tags(self, database):
        add(database)
        database.tag_recording("rec1", "बैठक")
        assert database.list_recordings(tag="बैठक")[0]["id"] == "rec1"

    def test_tagging_a_missing_recording_fails(self, database):
        with pytest.raises(LookupError):
            database.tag_recording("ghost", "x")

    def test_untag_removes_unused_tag_names(self, database):
        add(database)
        database.tag_recording("rec1", "temp")
        database.untag_recording("rec1", "temp")
        assert database.list_tags() == []

    def test_counts(self, database):
        add(database, "a")
        add(database, "b")
        database.tag_recording("a", "x")
        database.tag_recording("b", "x")
        assert database.list_tags_with_counts() == [{"name": "x", "count": 2}]


class TestSettings:
    def test_defaults_and_overwrite(self, database):
        assert database.get_setting("k") is None
        assert database.get_setting("k", "d") == "d"
        database.set_setting("k", "v1")
        database.set_setting("k", "v2")
        assert database.get_setting("k") == "v2"

    def test_many_values_are_stored_as_text(self, database):
        database.set_many_settings({"a": 1, "b": True, "c": "ü"})
        assert database.get_all_settings() == {"a": "1", "b": "True", "c": "ü"}


class TestStatistics:
    def test_empty_database(self, database):
        stats = database.statistics()
        assert stats["total_recordings"] == 0
        assert stats["average_duration_seconds"] == 0
        assert stats["filler_frequency"] == [] and stats["top_words"] == []

    def test_totals_languages_fillers_and_words(self, database):
        add(database, "a", duration_seconds=60, language="en", status="done")
        add(database, "b", duration_seconds=30, language="hi", status="failed")
        add(database, "c", duration_seconds=30, language="en", status="done")
        tid = database.add_transcript("a", "Sylva Sylva makes recording simple and the and", [], "m", "en", "clean")
        database.add_annotations(
            tid,
            [
                {"start_ms": 0, "end_ms": 1, "text": "Um", "type": "um"},
                {"start_ms": 2, "end_ms": 3, "text": "um", "type": "um"},
                {"start_ms": 4, "end_ms": 5, "text": "matlab", "type": "hinglish"},
            ],
            [{"start_ms": 0, "end_ms": 1, "text": "x x", "type": "word_repeat"}],
        )
        stats = database.statistics()
        assert stats["total_recordings"] == 3
        assert stats["total_duration_seconds"] == 120
        assert stats["average_duration_seconds"] == 40
        assert (stats["completed"], stats["failed"]) == (2, 1)
        assert stats["language_distribution"] == {"en": 2, "hi": 1}
        assert stats["total_fillers"] == 3 and stats["total_stammers"] == 1
        assert stats["filler_frequency"][0] == {"text": "um", "count": 2}
        words = {item["word"]: item["count"] for item in stats["top_words"]}
        assert words["sylva"] == 2
        assert "the" not in words and "and" not in words

    def test_unknown_language_is_grouped(self, database):
        add(database, "a")
        assert database.statistics()["language_distribution"] == {"unknown": 1}

    def test_word_cache_follows_new_transcripts(self, database):
        add(database)
        database.add_transcript("rec1", "banana banana", [], "m", "en", "clean")
        assert database.statistics()["top_words"][0]["word"] == "banana"
        database.add_transcript("rec1", "cherry cherry cherry", [], "m", "en", "clean")
        assert database.statistics()["top_words"][0]["word"] == "cherry"


class TestSchemaAndMigration:
    def test_user_version_and_pragmas(self, database):
        con = database.connection
        assert con.execute("PRAGMA user_version").fetchone()[0] == 2
        assert con.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert con.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert con.execute("PRAGMA mmap_size").fetchone()[0] == 0
        assert database.integrity_check() == ["ok"]

    def test_reopening_is_harmless(self, config):
        first = Database(config.database_path)
        add(first)
        first.add_transcript("rec1", "hello", [], "m", "en", "raw")
        first.close()
        second = Database(config.database_path)
        assert second.get_recording("rec1") is not None
        assert len(search_transcripts(second.connection, "hello")) == 1
        second.close()

    def test_old_database_without_new_columns_is_upgraded(self, tmp_path):
        path = tmp_path / "old.db"
        con = sqlite3.connect(path)
        con.executescript("""
            CREATE TABLE recordings (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, duration_seconds REAL NOT NULL,
                raw_audio_path TEXT NOT NULL, processed_audio_path TEXT, sample_rate INTEGER NOT NULL, device_info TEXT,
                status TEXT NOT NULL, error TEXT);
            CREATE TABLE transcripts (id INTEGER PRIMARY KEY AUTOINCREMENT, recording_id TEXT NOT NULL,
                tier TEXT NOT NULL, text TEXT NOT NULL, language_detected TEXT, created_at TEXT NOT NULL, model_used TEXT);
            CREATE TABLE filler_annotations (id INTEGER PRIMARY KEY AUTOINCREMENT, transcript_id INTEGER NOT NULL,
                start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, filler_text TEXT NOT NULL, filler_type TEXT NOT NULL);
            CREATE VIRTUAL TABLE transcript_search USING fts5(text, content='transcripts', content_rowid='id');
            INSERT INTO recordings VALUES ('old1','2025-01-01T00:00:00+00:00',5,'old1.wav',NULL,16000,NULL,'done',NULL);
            INSERT INTO transcripts VALUES (1,'old1','clean','mausam bahut acha hai मौसम','hi','2025-01-01T00:00:00+00:00','x');
            INSERT INTO transcript_search(transcript_search) VALUES('rebuild');
            """)
        con.commit()
        con.close()

        db = Database(path)
        try:
            columns = {row[1] for row in db.connection.execute("PRAGMA table_info(recordings)")}
            assert "language" in columns
            annotation_columns = {row[1] for row in db.connection.execute("PRAGMA table_info(filler_annotations)")}
            assert {"seg_index", "start_char", "end_char"} <= annotation_columns
            assert db.get_recording("old1")["status"] == "done"
            # The old full-text index used the default tokenizer; it has been rebuilt for Hindi.
            assert [r["recording_id"] for r in search_transcripts(db.connection, "मौसम")] == ["old1"]
            assert search_transcripts(db.connection, "मीसम") == []
            assert db.connection.execute("PRAGMA user_version").fetchone()[0] == 2
        finally:
            db.close()

    def test_search_index_can_be_rebuilt(self, database):
        add(database)
        database.add_transcript("rec1", "rebuild me", [], "m", "en", "raw")
        database.connection.execute("INSERT INTO transcript_search(transcript_search) VALUES('delete-all')")
        assert search_transcripts(database.connection, "rebuild") == []
        assert database.rebuild_search_index() == 1
        assert len(search_transcripts(database.connection, "rebuild")) == 1


class TestDamagedDatabase:
    def test_a_garbage_file_is_set_aside_and_a_fresh_database_is_created(self, tmp_path):
        path = tmp_path / "db" / "app.db"
        path.parent.mkdir()
        path.write_bytes(b"this is definitely not a sqlite database" * 50)
        db, warning = Database.open_or_quarantine(path)
        try:
            assert warning and "damaged" in warning
            assert db.count_recordings() == 0
            moved = list(path.parent.glob("app.db.corrupt-*"))
            assert len(moved) == 1 and moved[0].read_bytes().startswith(b"this is")
        finally:
            db.close()

    def test_a_healthy_database_opens_without_warning(self, config):
        db, warning = Database.open_or_quarantine(config.database_path)
        assert warning is None
        db.close()


class TestConcurrency:
    def test_many_threads_can_write_and_read(self, database):
        errors = []

        def worker(index):
            try:
                for item in range(20):
                    rec_id = f"t{index}-{item}"
                    add(database, rec_id)
                    database.add_transcript(rec_id, f"thread {index} item {item}", [], "m", "en", "clean")
                    database.list_recordings(limit=5)
                    search_transcripts_locked(database, "thread")
            except Exception as error:
                errors.append(error)

        def search_transcripts_locked(db, query):
            with db.lock:
                search_transcripts(db.connection, query, limit=5)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert errors == []
        assert database.count_recordings() == 120


class TestAudioFileHelpers:
    def test_resolve_finds_moved_files(self, tmp_path):
        data = tmp_path / "data"
        (data / "audio" / "raw").mkdir(parents=True)
        target = data / "audio" / "raw" / "abc.wav"
        target.write_bytes(b"x")
        assert files.resolve_audio_path("/old/computer/audio/raw/abc.wav", data) == target
        assert files.resolve_audio_path(str(target), data) == target
        assert files.resolve_audio_path("/nowhere/zzz.wav", data) is None
        assert files.resolve_audio_path(None, data) is None
        assert files.resolve_audio_path("", data) is None

    def test_only_files_inside_the_audio_folder_are_ever_deleted(self, tmp_path):
        data = tmp_path / "data"
        (data / "audio" / "raw").mkdir(parents=True)
        inside = data / "audio" / "raw" / "a.wav"
        inside.write_bytes(b"x")
        outside = tmp_path / "precious.wav"
        outside.write_bytes(b"x")
        removed = files.remove_audio_files([str(inside), str(outside), None, "", "../../precious.wav"], data)
        assert removed == 1
        assert not inside.exists() and outside.exists()

    def test_is_inside_rejects_traversal(self, tmp_path):
        folder = tmp_path / "f"
        folder.mkdir()
        assert files.is_inside(folder / "a.wav", folder)
        assert not files.is_inside(folder / ".." / "a.wav", folder)


class TestBackups:
    def populate(self, config, database):
        write_wav(config.raw_audio_dir / "rec1.wav", make_speechlike(1))
        add(database, raw_audio_path=str(config.raw_audio_dir / "rec1.wav"))
        database.add_transcript("rec1", "backup me please", [], "m", "en", "clean")

    def test_database_backup_is_consistent_and_labelled(self, config, database):
        self.populate(config, database)
        path = files.backup_database(database.connection, config.backups_dir, label="my label!/..")
        assert path.exists() and path.name.startswith("sylva_backup_")
        assert "/" not in path.name and ".." not in path.name
        assert files.validate_backup(path) == {"recordings": 1}

    def test_two_backups_in_the_same_second_do_not_overwrite_each_other(self, config, database):
        a = files.backup_database(database.connection, config.backups_dir)
        b = files.backup_database(database.connection, config.backups_dir)
        assert a != b and a.exists() and b.exists()

    def test_pruning_keeps_the_newest(self, config, database):
        for index in range(5):
            files.backup_database(database.connection, config.backups_dir, label=f"n{index}")
        assert files.prune_backups(config.backups_dir, keep=2) == 3
        assert len(files.list_backups(config.backups_dir)) == 2

    def test_full_backup_copies_audio_once(self, config, database):
        self.populate(config, database)
        first = files.backup_full(database.connection, config.data_root, config.backups_dir)
        assert first["audio_files_copied"] == 1 and first["audio_files_total"] == 1
        second = files.backup_full(database.connection, config.data_root, config.backups_dir)
        assert second["audio_files_copied"] == 0 and second["audio_files_total"] == 1
        listing = files.list_backups(config.backups_dir)
        assert [item["kind"] for item in listing] == ["full", "full"]
        assert all(item["audio_files_copied"] == 1 for item in listing)

    def test_backups_include_every_audio_format(self, config, database):
        for name in ("a.mp3", "b.m4a", "c.flac", "d.ogg"):
            (config.raw_audio_dir / name).write_bytes(b"not really audio")
        (config.raw_audio_dir / "notes.txt").write_text("ignore me")
        result = files.backup_full(database.connection, config.data_root, config.backups_dir)
        assert result["audio_files_total"] == 4

    def test_restore_brings_back_data_and_audio(self, config, database):
        self.populate(config, database)
        result = files.backup_full(database.connection, config.data_root, config.backups_dir)
        database.delete_recording("rec1")
        (config.raw_audio_dir / "rec1.wav").unlink()
        assert database.count_recordings() == 0

        database.restore_from(result["db_path"])
        assert files.restore_audio(result["manifest_path"], config.data_root) == 1
        assert database.get_recording("rec1") is not None
        assert (config.raw_audio_dir / "rec1.wav").exists()
        assert len(search_transcripts(database.connection, "backup")) == 1

    def test_restore_does_not_overwrite_existing_audio(self, config, database):
        self.populate(config, database)
        result = files.backup_full(database.connection, config.data_root, config.backups_dir)
        (config.raw_audio_dir / "rec1.wav").write_bytes(b"newer")
        assert files.restore_audio(result["manifest_path"], config.data_root) == 0
        assert (config.raw_audio_dir / "rec1.wav").read_bytes() == b"newer"

    def test_find_backup_only_serves_files_in_the_backup_folder(self, config, database):
        path = files.backup_database(database.connection, config.backups_dir)
        assert files.find_backup(config.backups_dir, path.name) == path
        assert files.find_backup(config.backups_dir, str(path)) == path
        outside = config.data_root / "elsewhere.db"
        outside.write_bytes(b"x")
        with pytest.raises(SylvaError) as caught:
            files.find_backup(config.backups_dir, str(outside))
        assert caught.value.code == SylvaErrorCode.NOT_FOUND
        with pytest.raises(SylvaError):
            files.find_backup(config.backups_dir, "../../etc/passwd")

    def test_a_file_that_is_not_a_backup_is_refused(self, tmp_path):
        bogus = tmp_path / "bogus.db"
        sqlite3.connect(bogus).executescript("CREATE TABLE unrelated (x);")
        with pytest.raises(SylvaError) as caught:
            files.validate_backup(bogus)
        assert caught.value.code == SylvaErrorCode.BACKUP_FAILED
        garbage = tmp_path / "garbage.db"
        garbage.write_bytes(b"junk" * 1000)
        with pytest.raises(SylvaError):
            files.validate_backup(garbage)

    def test_an_old_backup_is_migrated_when_restored(self, config, database, tmp_path):
        old = tmp_path / "sylva_backup_20250101T000000Z.db"
        con = sqlite3.connect(old)
        con.executescript("""
            CREATE TABLE recordings (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, duration_seconds REAL NOT NULL,
                raw_audio_path TEXT NOT NULL, processed_audio_path TEXT, sample_rate INTEGER NOT NULL, device_info TEXT,
                status TEXT NOT NULL, error TEXT);
            CREATE TABLE transcripts (id INTEGER PRIMARY KEY AUTOINCREMENT, recording_id TEXT NOT NULL,
                tier TEXT NOT NULL, text TEXT NOT NULL, language_detected TEXT, created_at TEXT NOT NULL, model_used TEXT);
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO recordings VALUES ('o','2025-01-01T00:00:00+00:00',3,'o.wav',NULL,16000,NULL,'done',NULL);
            """)
        con.commit()
        con.close()
        database.restore_from(old)
        assert database.get_recording("o")["status"] == "done"
        assert (
            database.connection.execute(
                "SELECT COUNT(*) FROM pragma_table_info('recordings') WHERE name='language'"
            ).fetchone()[0]
            == 1
        )

    def test_storage_stats(self, config, database):
        self.populate(config, database)
        stats = files.storage_stats(config.data_root, config.backups_dir)
        assert stats["raw_audio_bytes"] > 0
        assert stats["database_bytes"] > 0
        assert stats["free_bytes"] != 0
        assert set(stats) >= {"processed_audio_bytes", "backups_bytes", "models_bytes", "total_bytes"}
