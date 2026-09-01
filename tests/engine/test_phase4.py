import sqlite3
from pathlib import Path

from engine.config import Config
from engine.storage.db import Database
from engine.storage.search import search_transcripts, rebuild_fts_index
from engine.storage.files import backup_full, list_backups


def test_phase4_fts_search(tmp_path):
    config = Config(tmp_path / "data")
    config.ensure_directories()
    db = Database(config.database_path)
    
    db.add_recording({"id": "rec1", "duration_seconds": 10, "raw_audio_path": "a.wav", "sample_rate": 16000})
    db.add_transcript("rec1", "Hello world from Sylva", [], "fake", tier="clean")
    
    # search exact phrase
    res = search_transcripts(db.connection, '"Hello world"')
    assert len(res) == 1
    assert "Hello world" in res[0]["snippet"]
    
    # search prefix
    res = search_transcripts(db.connection, "Syl*")
    assert len(res) == 1
    
    # search missing
    res = search_transcripts(db.connection, "missing")
    assert len(res) == 0
    
    db.close()


def test_phase4_tags(tmp_path):
    config = Config(tmp_path / "data")
    config.ensure_directories()
    db = Database(config.database_path)
    
    db.add_recording({"id": "rec1", "duration_seconds": 10, "raw_audio_path": "a.wav", "sample_rate": 16000})
    db.add_recording({"id": "rec2", "duration_seconds": 20, "raw_audio_path": "b.wav", "sample_rate": 16000})
    
    db.tag_recording("rec1", "important")
    db.tag_recording("rec1", "meeting")
    db.tag_recording("rec2", "meeting")
    
    tags = db.list_tags()
    assert "important" in tags
    assert "meeting" in tags
    
    rec1_data = next(r for r in db.list_recordings() if r["id"] == "rec1")
    assert "important" in rec1_data["tags"]
    
    meeting_recs = db.list_recordings(tag="meeting")
    assert len(meeting_recs) == 2
    
    db.untag_recording("rec1", "important")
    rec1_data = next(r for r in db.list_recordings() if r["id"] == "rec1")
    assert "important" not in rec1_data["tags"]
    
    db.close()


def test_phase4_settings_persistence(tmp_path):
    config = Config(tmp_path / "data")
    config.ensure_directories()
    db = Database(config.database_path)
    
    assert config.model_size == "small"
    config.apply({"model_size": "large"})
    config.save_to_db(db)
    
    new_config = Config(tmp_path / "data")
    new_config.load_from_db(db)
    assert new_config.model_size == "large"
    
    db.close()


def test_phase4_backup(tmp_path):
    config = Config(tmp_path / "data")
    config.ensure_directories()
    db = Database(config.database_path)
    
    db.add_recording({"id": "rec1", "duration_seconds": 10, "raw_audio_path": "a.wav", "sample_rate": 16000})
    
    # Full backup
    result = backup_full(db.connection, config.data_root, config.backups_dir)
    assert Path(result["manifest_path"]).exists()
    assert Path(result["db_path"]).exists()
    
    backups = list_backups(config.backups_dir)
    assert len(backups) == 1
    
    db.close()
