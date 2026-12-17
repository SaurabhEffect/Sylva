-- Sylva database schema (user_version 2).
-- Every statement is idempotent: the file is executed each time the app starts.
-- {{FTS_TOKENIZE}} is replaced by db.py with the Unicode-aware FTS5 tokenizer option.

CREATE TABLE IF NOT EXISTS recordings (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    duration_seconds REAL NOT NULL,
    raw_audio_path TEXT NOT NULL,
    processed_audio_path TEXT,
    sample_rate INTEGER NOT NULL,
    language TEXT,
    device_info TEXT,
    status TEXT NOT NULL CHECK (status IN ('queued','recorded','processing','done','failed')),
    error TEXT
);

CREATE TABLE IF NOT EXISTS transcripts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id TEXT NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    tier TEXT NOT NULL CHECK (tier IN ('raw','clean','rephrased')),
    text TEXT NOT NULL,
    language_detected TEXT,
    created_at TEXT NOT NULL,
    model_used TEXT
);

CREATE TABLE IF NOT EXISTS transcript_segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transcript_id INTEGER NOT NULL REFERENCES transcripts(id) ON DELETE CASCADE,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    text TEXT NOT NULL,
    confidence REAL
);

CREATE TABLE IF NOT EXISTS filler_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transcript_id INTEGER NOT NULL REFERENCES transcripts(id) ON DELETE CASCADE,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    filler_text TEXT NOT NULL,
    filler_type TEXT NOT NULL,
    seg_index INTEGER,
    start_char INTEGER,
    end_char INTEGER
);

CREATE TABLE IF NOT EXISTS stammer_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transcript_id INTEGER NOT NULL REFERENCES transcripts(id) ON DELETE CASCADE,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    pattern_type TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    seg_index INTEGER,
    start_char INTEGER,
    end_char INTEGER
);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS recording_tags (
    recording_id TEXT NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (recording_id, tag_id)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS recordings_created_at ON recordings(created_at);
CREATE INDEX IF NOT EXISTS recordings_status ON recordings(status);
CREATE INDEX IF NOT EXISTS transcripts_recording_id ON transcripts(recording_id, tier);
CREATE INDEX IF NOT EXISTS segments_transcript_id ON transcript_segments(transcript_id);
CREATE INDEX IF NOT EXISTS fillers_transcript_id ON filler_annotations(transcript_id);
CREATE INDEX IF NOT EXISTS stammers_transcript_id ON stammer_annotations(transcript_id);
CREATE INDEX IF NOT EXISTS recording_tags_tag_id ON recording_tags(tag_id);

CREATE VIRTUAL TABLE IF NOT EXISTS transcript_search USING fts5(
    text,
    content='transcripts',
    content_rowid='id',
    tokenize={{FTS_TOKENIZE}}
);

CREATE TRIGGER IF NOT EXISTS transcripts_ai AFTER INSERT ON transcripts BEGIN
    INSERT INTO transcript_search(rowid, text)
    VALUES (new.id, new.text);
END;

CREATE TRIGGER IF NOT EXISTS transcripts_ad AFTER DELETE ON transcripts BEGIN
    INSERT INTO transcript_search(transcript_search, rowid, text)
    VALUES ('delete', old.id, old.text);
END;

CREATE TRIGGER IF NOT EXISTS transcripts_au AFTER UPDATE ON transcripts BEGIN
    INSERT INTO transcript_search(transcript_search, rowid, text)
    VALUES ('delete', old.id, old.text);
    INSERT INTO transcript_search(rowid, text)
    VALUES (new.id, new.text);
END;
