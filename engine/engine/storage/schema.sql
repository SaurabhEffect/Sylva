CREATE TABLE IF NOT EXISTS recordings (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    duration_seconds REAL NOT NULL,
    raw_audio_path TEXT NOT NULL,
    processed_audio_path TEXT,
    sample_rate INTEGER NOT NULL,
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
CREATE INDEX IF NOT EXISTS recordings_created_at ON recordings(created_at);
CREATE INDEX IF NOT EXISTS transcripts_recording_id ON transcripts(recording_id);

CREATE TABLE IF NOT EXISTS filler_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transcript_id INTEGER NOT NULL REFERENCES transcripts(id) ON DELETE CASCADE,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    filler_text TEXT NOT NULL,
    filler_type TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stammer_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transcript_id INTEGER NOT NULL REFERENCES transcripts(id) ON DELETE CASCADE,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    pattern_type TEXT NOT NULL,
    raw_text TEXT NOT NULL
);
