import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.executescript(
            (Path(__file__).with_name("schema.sql")).read_text()
        )
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()

    def add_recording(self, recording: dict) -> None:
        columns = (
            "id",
            "created_at",
            "duration_seconds",
            "raw_audio_path",
            "processed_audio_path",
            "sample_rate",
            "device_info",
            "status",
            "error",
        )
        values = [recording.get(column) for column in columns]
        values[1] = values[1] or datetime.now(timezone.utc).isoformat()
        values[7] = values[7] or "recorded"
        values[6] = json.dumps(values[6]) if isinstance(values[6], dict) else values[6]
        with self.connection:
            self.connection.execute(
                f"INSERT INTO recordings ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                values,
            )

    def update_recording(self, recording_id: str, **fields) -> None:
        allowed = {"processed_audio_path", "status", "error", "duration_seconds"}
        fields = {key: value for key, value in fields.items() if key in allowed}
        if not fields:
            return
        with self.connection:
            self.connection.execute(
                "UPDATE recordings SET "
                + ", ".join(f"{key} = ?" for key in fields)
                + " WHERE id = ?",
                [*fields.values(), recording_id],
            )

    def recover_interrupted(self) -> int:
        with self.connection:
            cursor = self.connection.execute(
                "UPDATE recordings SET status = 'failed', error = 'interrupted job; retry required' WHERE status = 'processing'"
            )
        return cursor.rowcount

    def add_transcript(
        self,
        recording_id: str,
        text: str,
        segments: Iterable[dict],
        model_used: str,
        language: str | None = None,
        tier: str = "raw",
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self.connection:
            cursor = self.connection.execute(
                "INSERT INTO transcripts (recording_id,tier,text,language_detected,created_at,model_used) VALUES (?,?,?,?,?,?)",
                (recording_id, tier, text, language, now, model_used),
            )
            transcript_id = cursor.lastrowid
            self.connection.executemany(
                "INSERT INTO transcript_segments (transcript_id,start_ms,end_ms,text,confidence) VALUES (?,?,?,?,?)",
                [
                    (
                        transcript_id,
                        int(segment["start"] * 1000),
                        int(segment["end"] * 1000),
                        segment["text"],
                        segment.get("confidence"),
                    )
                    for segment in segments
                ],
            )
        return transcript_id

    def add_annotations(
        self, transcript_id: int, fillers: Iterable[dict], stammers: Iterable[dict]
    ) -> None:
        with self.connection:
            self.connection.executemany(
                "INSERT INTO filler_annotations (transcript_id,start_ms,end_ms,filler_text,filler_type) VALUES (?,?,?,?,?)",
                [
                    (
                        transcript_id,
                        item["start_ms"],
                        item["end_ms"],
                        item["text"],
                        item["type"],
                    )
                    for item in fillers
                ],
            )
            self.connection.executemany(
                "INSERT INTO stammer_annotations (transcript_id,start_ms,end_ms,pattern_type,raw_text) VALUES (?,?,?,?,?)",
                [
                    (
                        transcript_id,
                        item["start_ms"],
                        item["end_ms"],
                        item["type"],
                        item["text"],
                    )
                    for item in stammers
                ],
            )

    def get_recording(self, recording_id: str):
        self.connection.row_factory = sqlite3.Row
        return self.connection.execute(
            "SELECT * FROM recordings WHERE id = ?", (recording_id,)
        ).fetchone()

    def list_recordings(self) -> list[dict]:
        self.connection.row_factory = sqlite3.Row
        rows = self.connection.execute(
            "SELECT r.*, (SELECT text FROM transcripts WHERE recording_id = r.id AND tier = 'clean' ORDER BY id DESC LIMIT 1) AS preview "
            "FROM recordings r ORDER BY r.created_at DESC"
        ).fetchall()
        return [dict(row) for row in rows]

    def get_transcripts(self, recording_id: str) -> dict:
        self.connection.row_factory = sqlite3.Row
        transcripts = self.connection.execute(
            "SELECT * FROM transcripts WHERE recording_id = ? ORDER BY id", (recording_id,)
        ).fetchall()
        result = {}
        for transcript in transcripts:
            row = dict(transcript)
            row["segments"] = [
                dict(segment)
                for segment in self.connection.execute(
                    "SELECT start_ms,end_ms,text,confidence FROM transcript_segments WHERE transcript_id = ? ORDER BY start_ms",
                    (transcript["id"],),
                ).fetchall()
            ]
            result[transcript["tier"]] = row
        return result
