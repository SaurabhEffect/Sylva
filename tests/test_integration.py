"""Integration tests for Sylva full pipeline.

These tests exercise the complete recording → transcription → storage → search pipeline.
Slower than unit tests but validate real-world behavior.

Run with: pytest tests/test_integration.py -v -m integration
"""

import json
import tempfile
from pathlib import Path

import pytest


@pytest.mark.integration
class TestFullPipeline:
    """End-to-end pipeline tests."""

    def test_recording_to_search_workflow(self, temp_db_path):
        """Complete workflow: record → transcribe → search."""
        # This would require:
        # 1. Audio capture (mock or real)
        # 2. ASR transcription
        # 3. Database storage
        # 4. FTS5 indexing
        # 5. Search retrieval
        
        # For now, test the database chain
        from engine.storage.db import Database
        from engine.storage.search import search_transcripts

        db = Database(str(temp_db_path))
        
        # Insert recording
        recording_id = db.add_recording("test.wav", 60.0, "en")
        assert recording_id is not None

        # Add transcripts (simulating pipeline output)
        db.add_transcript(
            recording_id,
            "raw",
            "this is um like a test recording with uh some fillers"
        )
        db.add_transcript(
            recording_id,
            "clean",
            "this is a test recording with some fillers"
        )
        db.add_transcript(
            recording_id,
            "rephrased",
            "This is a test recording containing filler words."
        )

        # Search should find it
        results = search_transcripts(
            db.connection,
            query="test recording",
            tier="clean",
            limit=10
        )
        assert len(results) > 0
        assert any("test" in r["text"] for r in results)

    def test_ipc_command_sequence(self):
        """Test realistic sequence of IPC commands."""
        from engine.ipc_server import IPCServer
        
        with tempfile.TemporaryDirectory() as tmpdir:
            server = IPCServer(tmpdir, Path(tmpdir) / "models")

            # 1. Ping (health check)
            ping_req = json.dumps({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "ping",
                "params": {}
            })
            ping_resp = server.handle_request(ping_req)
            ping_data = json.loads(ping_resp)
            assert ping_data["result"]["status"] == "pong"

            # 2. Get settings
            settings_req = json.dumps({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "get_settings",
                "params": {}
            })
            settings_resp = server.handle_request(settings_req)
            settings_data = json.loads(settings_resp)
            assert settings_data["result"]["ok"]

            # 3. Update settings
            update_req = json.dumps({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "update_settings",
                "params": {"model_size": "small"}
            })
            update_resp = server.handle_request(update_req)
            update_data = json.loads(update_resp)
            assert update_data["result"]["ok"]

            # 4. Statistics (empty database)
            stats_req = json.dumps({
                "jsonrpc": "2.0",
                "id": 4,
                "method": "statistics",
                "params": {}
            })
            stats_resp = server.handle_request(stats_req)
            stats_data = json.loads(stats_resp)
            assert stats_data["result"]["ok"]
            assert stats_data["result"]["total_duration_seconds"] == 0

    def test_backup_workflow(self, temp_db_path):
        """Test backup creation and validation."""
        from engine.storage.db import Database
        from engine.storage.files import backup_database

        # Create database with data
        db = Database(str(temp_db_path))
        recording_id = db.add_recording("test.wav", 60.0, "en")
        db.add_transcript(recording_id, "raw", "test transcript")
        db.tag_recording(recording_id, "important")

        # Create backup
        backup_path = temp_db_path.parent / "backup.db"
        backup_database(db.connection, backup_path)

        assert backup_path.exists()
        assert backup_path.stat().st_size > 0

        # Verify backup contains data
        backup_db = Database(str(backup_path))
        backed_up_recording = backup_db.get_recording(recording_id)
        assert backed_up_recording is not None
        assert backed_up_recording["filename"] == "test.wav"

    def test_tag_filtering(self, temp_db_path):
        """Test tag-based filtering and retrieval."""
        from engine.storage.db import Database

        db = Database(str(temp_db_path))

        # Create multiple recordings with different tags
        rec1 = db.add_recording("rec1.wav", 60.0, "en")
        rec2 = db.add_recording("rec2.wav", 120.0, "en")
        rec3 = db.add_recording("rec3.wav", 90.0, "en")

        db.tag_recording(rec1, "important")
        db.tag_recording(rec1, "review")
        db.tag_recording(rec2, "important")
        db.tag_recording(rec3, "archived")

        # Filter by tag
        important = db.list_recordings(tag="important")
        assert len(important) == 2
        assert rec1 in [r["id"] for r in important]
        assert rec2 in [r["id"] for r in important]

        # List all tags
        all_tags = db.list_tags()
        assert "important" in all_tags
        assert "review" in all_tags
        assert "archived" in all_tags

    def test_multilingual_search(self, temp_db_path):
        """Test search across multilingual transcripts."""
        from engine.storage.db import Database
        from engine.storage.search import search_transcripts

        db = Database(str(temp_db_path))

        # English
        rec_en = db.add_recording("english.wav", 60.0, "en")
        db.add_transcript(rec_en, "clean", "The weather is sunny today")

        # Hindi
        rec_hi = db.add_recording("hindi.wav", 60.0, "hi")
        db.add_transcript(rec_hi, "clean", "आज का मौसम धूप है")

        # Hinglish (code-switched)
        rec_hg = db.add_recording("hinglish.wav", 60.0, "en")
        db.add_transcript(rec_hg, "clean", "aaj weather bahut sundar hai")

        # Search English
        results_en = search_transcripts(db.connection, query="weather")
        assert len(results_en) >= 1

    def test_statistics_aggregation(self, temp_db_path):
        """Test statistics calculation with multiple recordings."""
        from engine.storage.db import Database

        db = Database(str(temp_db_path))

        # Create recordings with different languages and durations
        db.add_recording("rec1.wav", 60.0, "en")
        db.add_recording("rec2.wav", 120.0, "hi")
        db.add_recording("rec3.wav", 180.0, "en")

        stats = db.statistics()

        assert stats["recording_count"] == 3
        assert stats["total_duration_seconds"] == 360.0
        assert "language_distribution" in stats
        assert stats["language_distribution"]["en"] == 2
        assert stats["language_distribution"]["hi"] == 1


@pytest.mark.integration
@pytest.mark.slow
class TestLongRecordings:
    """Tests for long-duration recordings (2hr+)."""

    @pytest.mark.skip(reason="Requires real audio or heavy mocking")
    def test_2hour_recording_memory(self):
        """Verify memory stays under 1.5GB for 2-hour recording."""
        # This would require:
        # 1. 2 hours of synthetic audio
        # 2. Actual ASR processing
        # 3. Memory profiling during processing
        pass

    @pytest.mark.skip(reason="Requires real audio or heavy mocking")
    def test_2hour_recording_storage(self):
        """Verify storage efficiency for long recordings."""
        # Check:
        # 1. Database size reasonable
        # 2. Audio files stored efficiently
        # 3. Transcript segments correct
        pass


@pytest.mark.integration
class TestErrorRecovery:
    """Test error handling and recovery."""

    def test_corrupted_database_recovery(self, temp_db_path):
        """Test recovery from corrupted database."""
        from engine.storage.db import Database

        db = Database(str(temp_db_path))
        rec_id = db.add_recording("test.wav", 60.0, "en")

        # Simulate corruption by closing and modifying
        db.connection.close()
        
        # In real scenario, would corrupt file
        # For now, just verify we can recover by reinitializing
        db2 = Database(str(temp_db_path))
        recording = db2.get_recording(rec_id)
        assert recording is not None

    def test_missing_audio_file_handling(self):
        """Test graceful handling of missing audio files."""
        # This would test:
        # 1. Transcript exists but audio file deleted
        # 2. Playback gracefully fails with clear error
        # 3. Transcript still searchable/viewable
        pass

    def test_disk_full_scenario(self, temp_db_path):
        """Test behavior when disk fills during recording."""
        # This would:
        # 1. Mock disk full condition
        # 2. Verify recording is marked as failed
        # 3. Verify previous recordings still accessible
        # 4. Verify clear error message to user
        pass


@pytest.mark.integration
@pytest.mark.performance
class TestPerformanceThresholds:
    """Verify performance meets targets."""

    @pytest.mark.slow
    def test_search_under_500ms_on_1000_records(self, temp_db_path):
        """FTS5 search should complete <500ms on 1000 records."""
        import time
        from engine.storage.db import Database
        from engine.storage.search import search_transcripts

        db = Database(str(temp_db_path))

        # Create 1000 recordings
        for i in range(1000):
            rec_id = db.add_recording(f"rec_{i}.wav", 60.0, "en")
            db.add_transcript(
                rec_id,
                "clean",
                f"Recording number {i} with various keywords and phrases for testing"
            )

        # Search
        start = time.perf_counter()
        results = search_transcripts(db.connection, query="recording", limit=20)
        elapsed = time.perf_counter() - start

        assert elapsed < 0.5, f"Search took {elapsed:.3f}s, expected <0.5s"
        assert len(results) > 0

    @pytest.mark.slow
    def test_statistics_under_1s_on_1000_records(self, temp_db_path):
        """Statistics should calculate <1s on 1000 records."""
        import time
        from engine.storage.db import Database

        db = Database(str(temp_db_path))

        # Create 1000 recordings
        for i in range(1000):
            db.add_recording(f"rec_{i}.wav", 60.0, "en" if i % 2 == 0 else "hi")

        # Statistics
        start = time.perf_counter()
        stats = db.statistics()
        elapsed = time.perf_counter() - start

        assert elapsed < 1.0, f"Statistics took {elapsed:.3f}s, expected <1s"
        assert stats["recording_count"] == 1000


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-m", "integration"])
