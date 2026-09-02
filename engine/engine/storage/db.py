import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.executescript(
            (Path(__file__).with_name("schema.sql")).read_text()
        )
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info(recordings)")}
        if "language" not in columns:
            self.connection.execute("ALTER TABLE recordings ADD COLUMN language TEXT")
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()

    def add_recording(
        self,
        recording: dict | str | None = None,
        duration_seconds: float | None = None,
        language: str | None = None,
        **kwargs,
    ) -> str:
        if recording is None:
            recording = kwargs.pop("filename", None) or kwargs.pop("raw_audio_path", None) or kwargs.pop("id", None) or f"rec_{datetime.now(timezone.utc).timestamp()}"

        if isinstance(recording, str):
            recording = {
                "id": kwargs.pop("id", recording),
                "filename": kwargs.pop("filename", recording),
                "raw_audio_path": kwargs.pop("raw_audio_path", recording),
                "processed_audio_path": kwargs.pop("processed_audio_path", None),
                "duration_seconds": float(
                    duration_seconds
                    if duration_seconds is not None
                    else kwargs.pop("duration", kwargs.pop("duration_seconds", 0.0))
                ),
                "sample_rate": kwargs.pop("sample_rate", 16000),
                "device_info": kwargs.pop("device_info", None),
                "status": kwargs.pop("status", "recorded"),
                "error": kwargs.pop("error", None),
                "created_at": kwargs.pop("created_at", None),
                "language": language,
            }
        elif not isinstance(recording, dict):
            raise TypeError("recording must be a mapping or filename string")

        recording = dict(recording)
        recording_id = str(
            recording.get("id")
            or recording.get("recording_id")
            or recording.get("filename")
            or recording.get("raw_audio_path")
            or f"rec_{datetime.now(timezone.utc).timestamp()}"
        )
        recording["id"] = recording_id
        recording.setdefault("created_at", datetime.now(timezone.utc).isoformat())
        recording.setdefault("duration_seconds", 0.0)
        recording.setdefault("raw_audio_path", recording.get("filename") or "")
        recording.setdefault("sample_rate", 16000)
        recording.setdefault("status", "recorded")
        recording.setdefault("device_info", None)
        recording.setdefault("error", None)
        recording["filename"] = recording.get("filename") or recording.get("raw_audio_path") or recording_id

        columns = (
            "id",
            "created_at",
            "duration_seconds",
            "raw_audio_path",
            "processed_audio_path",
            "sample_rate",
            "language",
            "device_info",
            "status",
            "error",
        )
        values = [recording.get(column) for column in columns]
        values[1] = values[1] or datetime.now(timezone.utc).isoformat()
        values[8] = values[8] or "recorded"
        values[7] = json.dumps(values[7]) if isinstance(values[7], dict) else values[7]
        with self.connection:
            self.connection.execute(
                f"INSERT INTO recordings ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                values,
            )
        return recording_id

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

    def get_recording(self, recording_id: str):
        self.connection.row_factory = sqlite3.Row
        row = self.connection.execute(
            "SELECT * FROM recordings WHERE id = ?", (recording_id,)
        ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["filename"] = item.get("raw_audio_path") or item.get("filename")
        return item

    def list_recordings(self, *, tag: Optional[str] = None) -> list[dict]:
        self.connection.row_factory = sqlite3.Row
        if tag:
            rows = self.connection.execute(
                "SELECT r.*, "
                "  (SELECT text FROM transcripts WHERE recording_id = r.id AND tier = 'clean' ORDER BY id DESC LIMIT 1) AS preview "
                "FROM recordings r "
                "JOIN recording_tags rt ON rt.recording_id = r.id "
                "JOIN tags t ON t.id = rt.tag_id "
                "WHERE t.name = ? "
                "ORDER BY r.created_at DESC",
                (tag,),
            ).fetchall()
        else:
            rows = self.connection.execute(
                "SELECT r.*, "
                "  (SELECT text FROM transcripts WHERE recording_id = r.id AND tier = 'clean' ORDER BY id DESC LIMIT 1) AS preview "
                "FROM recordings r ORDER BY r.created_at DESC"
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["tags"] = self._recording_tags(item["id"])
            result.append(item)
        return result

    def _recording_tags(self, recording_id: str) -> list[str]:
        return [
            row[0]
            for row in self.connection.execute(
                "SELECT t.name FROM tags t "
                "JOIN recording_tags rt ON rt.tag_id = t.id "
                "WHERE rt.recording_id = ?",
                (recording_id,),
            ).fetchall()
        ]

    def add_transcript(
        self,
        recording_id: str,
        text_or_tier: str,
        segments_or_text: Iterable[dict] | str | None = None,
        model_used: str | None = None,
        language: str | None = None,
        tier: str = "raw",
    ) -> int:
        if isinstance(segments_or_text, str):
            tier = text_or_tier if text_or_tier in {"raw", "clean", "rephrased"} else tier
            text = segments_or_text
            segments: Iterable[dict] = []
            model_used = model_used or "legacy"
        else:
            text = text_or_tier
            segments = segments_or_text or []
            model_used = model_used or "legacy"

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
            row["fillers"] = [
                dict(a)
                for a in self.connection.execute(
                    "SELECT start_ms,end_ms,filler_text,filler_type FROM filler_annotations WHERE transcript_id = ? ORDER BY start_ms",
                    (transcript["id"],),
                ).fetchall()
            ]
            row["stammers"] = [
                dict(a)
                for a in self.connection.execute(
                    "SELECT start_ms,end_ms,pattern_type,raw_text FROM stammer_annotations WHERE transcript_id = ? ORDER BY start_ms",
                    (transcript["id"],),
                ).fetchall()
            ]
            result[transcript["tier"]] = row

        class TranscriptMap(dict):
            def __iter__(self):
                return iter(self.values())

        return TranscriptMap(result)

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

    def add_tag(self, name: str) -> int:
        name = name.strip()
        with self.connection:
            existing = self.connection.execute(
                "SELECT id FROM tags WHERE name = ?", (name,)
            ).fetchone()
            if existing:
                return existing[0]
            cursor = self.connection.execute(
                "INSERT INTO tags (name) VALUES (?)", (name,)
            )
            return cursor.lastrowid

    def tag_recording(self, recording_id: str, tag_name: str) -> None:
        tag_id = self.add_tag(tag_name)
        with self.connection:
            self.connection.execute(
                "INSERT OR IGNORE INTO recording_tags (recording_id, tag_id) VALUES (?, ?)",
                (recording_id, tag_id),
            )

    def untag_recording(self, recording_id: str, tag_name: str) -> None:
        with self.connection:
            self.connection.execute(
                "DELETE FROM recording_tags WHERE recording_id = ? AND tag_id = "
                "(SELECT id FROM tags WHERE name = ?)",
                (recording_id, tag_name),
            )

    def list_tags(self) -> list[str]:
        return [
            row[0]
            for row in self.connection.execute(
                "SELECT name FROM tags ORDER BY name"
            ).fetchall()
        ]

    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self.connection.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def get_all_settings(self) -> dict[str, str]:
        return dict(
            self.connection.execute("SELECT key, value FROM settings").fetchall()
        )

    def set_many_settings(self, settings: dict[str, str]) -> None:
        with self.connection:
            self.connection.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                list(settings.items()),
            )

    def statistics(self) -> dict:
        self.connection.row_factory = None

        total_recordings = self.connection.execute("SELECT COUNT(*) FROM recordings").fetchone()[0]
        total_duration = self.connection.execute("SELECT COALESCE(SUM(duration_seconds), 0) FROM recordings").fetchone()[0]
        completed = self.connection.execute("SELECT COUNT(*) FROM recordings WHERE status = 'done'").fetchone()[0]
        failed = self.connection.execute("SELECT COUNT(*) FROM recordings WHERE status = 'failed'").fetchone()[0]

        filler_frequency = [
            {"text": row[0], "count": row[1]}
            for row in self.connection.execute(
                "SELECT filler_text, COUNT(*) AS cnt FROM filler_annotations GROUP BY filler_text ORDER BY cnt DESC LIMIT 10"
            ).fetchall()
        ]

        total_fillers = self.connection.execute("SELECT COUNT(*) FROM filler_annotations").fetchone()[0]
        total_stammers = self.connection.execute("SELECT COUNT(*) FROM stammer_annotations").fetchone()[0]

        daily_activity = [
            {"date": row[0], "count": row[1], "duration": row[2]}
            for row in self.connection.execute(
                "SELECT DATE(created_at) AS day, COUNT(*), COALESCE(SUM(duration_seconds), 0) "
                "FROM recordings WHERE created_at >= DATE('now', '-30 days') GROUP BY day ORDER BY day"
            ).fetchall()
        ]

        word_rows = self.connection.execute("SELECT text FROM transcripts WHERE tier = 'clean'").fetchall()
        word_freq = _word_frequency(" ".join(row[0] for row in word_rows if row[0]))

        languages = [
            {"language": row[0] or "unknown", "count": row[1]}
            for row in self.connection.execute(
                "SELECT language_detected, COUNT(*) FROM transcripts WHERE tier = 'raw' GROUP BY language_detected ORDER BY COUNT(*) DESC"
            ).fetchall()
        ]

        language_distribution = {
            row[0] or "unknown": row[1]
            for row in self.connection.execute(
                "SELECT language, COUNT(*) FROM recordings WHERE language IS NOT NULL GROUP BY language"
            ).fetchall()
        }

        return {
            "total_recordings": total_recordings,
            "recording_count": total_recordings,
            "total_duration_seconds": total_duration,
            "total_duration": total_duration,
            "completed": completed,
            "failed": failed,
            "total_fillers": total_fillers,
            "total_stammers": total_stammers,
            "filler_frequency": filler_frequency,
            "daily_activity": daily_activity,
            "top_words": word_freq[:20],
            "languages": languages,
            "language_distribution": language_distribution,
        }


def _word_frequency(text: str, stop_words: set | None = None) -> list[dict]:
    if stop_words is None:
        stop_words = {
            "the", "a", "an", "is", "was", "are", "were", "be", "been", "being",
            "have", "has", "had", "do", "does", "did", "will", "would", "shall",
            "should", "may", "might", "must", "can", "could", "i", "you", "he",
            "she", "it", "we", "they", "me", "him", "her", "us", "them", "my",
            "your", "his", "its", "our", "their", "mine", "yours", "hers",
            "ours", "theirs", "this", "that", "these", "those", "in", "on",
            "at", "to", "for", "of", "with", "by", "from", "up", "about",
            "into", "through", "during", "before", "after", "above", "below",
            "between", "and", "but", "or", "so", "if", "than", "not", "no",
            "just", "very", "too", "also", "all", "each", "every", "any",
            "both", "few", "more", "most", "other", "some", "such", "only",
            "same", "as", "there", "here", "where", "when", "what", "which",
            "who", "whom", "how", "then", "now", "out", "over",
            "ka", "ke", "ki", "ko", "se", "me", "ne", "hai", "hain", "tha",
            "thi", "the", "ye", "wo", "jo", "aur", "par", "tak", "bhi",
            "nahi", "na", "ho", "toh", "kya",
        }
    import re
    words = re.findall(r"\w+", text.lower())
    freq: dict[str, int] = {}
    for word in words:
        if len(word) < 2 or word in stop_words:
            continue
        freq[word] = freq.get(word, 0) + 1
    return sorted(
        [{"word": w, "count": c} for w, c in freq.items()],
        key=lambda x: x["count"],
        reverse=True,
    )
