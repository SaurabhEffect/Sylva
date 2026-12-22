"""SQLite access layer for recordings and transcripts."""

from __future__ import annotations
import contextlib
import functools
import json
import logging
import sqlite3
import threading
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from engine.analysis.stopwords import STOP_WORDS
from engine.text import TOKEN_RE, fts_tokenize_option, nfc, sql_quote

logger = logging.getLogger(__name__)
SCHEMA_VERSION = 2
SCHEMA_PATH = Path(__file__).with_name("schema.sql")
TIERS = ("raw", "clean", "rephrased")
PREVIEW_CHARS = 280

_RECORDING_COLUMNS = (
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
_UPDATABLE = frozenset(
    {
        "raw_audio_path",
        "processed_audio_path",
        "status",
        "error",
        "duration_seconds",
        "language",
        "sample_rate",
        "device_info",
    }
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _synchronized(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)

    return wrapper


def _parse_info(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.startswith("{"):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _decorate_recording(item: dict) -> dict:
    info = _parse_info(item.get("device_info"))
    item["source"] = info.get("source")
    item["original_name"] = info.get("original_name")
    item["filename"] = item.get("raw_audio_path") or item.get("filename")
    return item


class TranscriptMap(dict):
    """``{tier: transcript}`` whose iteration yields the transcripts (legacy behaviour)."""

    def __iter__(self):
        return iter(self.values())


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._depth = 0
        self._closed = False
        self._words_cache: tuple[tuple[int, int], list[dict]] | None = None
        self.connection = sqlite3.connect(
            str(self.path), timeout=30, check_same_thread=False
        )
        self.connection.row_factory = sqlite3.Row
        try:
            self._configure()
            self._init_schema()
        except BaseException:
            self.connection.close()
            raise

    def _configure(self) -> None:
        con = self.connection
        con.execute("PRAGMA foreign_keys = ON")
        try:
            con.execute("PRAGMA journal_mode = WAL")
        except sqlite3.DatabaseError as error:  # e.g. network drives
            logger.warning("WAL journal mode unavailable: %s", error)
        con.execute("PRAGMA synchronous = NORMAL")
        con.execute("PRAGMA busy_timeout = 30000")
        con.execute("PRAGMA cache_size = -2048")  # about 2 MB of page cache
        con.execute("PRAGMA mmap_size = 0")  # never map the file into memory
        con.execute("PRAGMA journal_size_limit = 33554432")  # keep the WAL under 32 MB

    def _init_schema(self) -> None:
        con = self.connection
        with self.lock:
            old_fts = con.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'transcript_search'"
            ).fetchone()
            rebuild_fts = False
            if old_fts is not None and "tokenchars" not in (old_fts[0] or ""):
                con.executescript(
                    "DROP TRIGGER IF EXISTS transcripts_ai;"
                    "DROP TRIGGER IF EXISTS transcripts_ad;"
                    "DROP TRIGGER IF EXISTS transcripts_au;"
                    "DROP TABLE IF EXISTS transcript_search;"
                )
                rebuild_fts = True

            script = SCHEMA_PATH.read_text(encoding="utf-8").replace(
                "{{FTS_TOKENIZE}}", sql_quote(fts_tokenize_option())
            )
            con.executescript(script)

            self._add_missing_columns("recordings", {"language": "TEXT"})
            annotation_columns = {
                "seg_index": "INTEGER",
                "start_char": "INTEGER",
                "end_char": "INTEGER",
            }
            self._add_missing_columns("filler_annotations", annotation_columns)
            self._add_missing_columns("stammer_annotations", annotation_columns)

            if rebuild_fts or not self._fts_in_sync():
                self.rebuild_search_index()
            con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            con.commit()

    def _add_missing_columns(self, table: str, columns: dict[str, str]) -> None:
        existing = {
            row[1] for row in self.connection.execute(f"PRAGMA table_info({table})")
        }
        for name, ddl in columns.items():
            if name not in existing:
                self.connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    def _fts_in_sync(self) -> bool:
        try:
            transcripts = self.connection.execute(
                "SELECT COUNT(*) FROM transcripts"
            ).fetchone()[0]
            indexed = self.connection.execute(
                "SELECT COUNT(*) FROM transcript_search_docsize"
            ).fetchone()[0]
            return transcripts == indexed
        except sqlite3.DatabaseError:
            return False

    @_synchronized
    def rebuild_search_index(self) -> int:
        """Rebuild the full-text index from the ``transcripts`` table."""
        with self.transaction():
            self.connection.execute(
                "INSERT INTO transcript_search(transcript_search) VALUES('rebuild')"
            )
        return self.connection.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0]

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Group several writes into one atomic commit (re-entrant)."""
        with self.lock:
            if self._depth:
                self._depth += 1
                try:
                    yield self.connection
                finally:
                    self._depth -= 1
                return
            self._depth = 1
            try:
                with self.connection:  # commit on success, roll back on error
                    yield self.connection
            finally:
                self._depth = 0

    def close(self) -> None:
        with self.lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.connection.execute("PRAGMA optimize")
                self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            finally:
                self.connection.close()

    @_synchronized
    def add_recording(
        self,
        recording: dict | str | None = None,
        duration_seconds: float | None = None,
        language: str | None = None,
        **kwargs,
    ) -> str:
        """Insert a recording and return its id.
        Accepts a mapping, or the older ``add_recording("file.wav", 60.0, "en")`` form.
        """
        if recording is None:
            recording = (
                kwargs.pop("filename", None)
                or kwargs.pop("raw_audio_path", None)
                or kwargs.pop("id", None)
                or f"rec_{datetime.now(UTC).timestamp()}"
            )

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
        if language is not None:
            recording.setdefault("language", language)
        recording_id = str(
            recording.get("id")
            or recording.get("recording_id")
            or recording.get("filename")
            or recording.get("raw_audio_path")
            or f"rec_{datetime.now(UTC).timestamp()}"
        )
        recording["id"] = recording_id
        recording["created_at"] = recording.get("created_at") or _now()
        recording["duration_seconds"] = float(recording.get("duration_seconds") or 0.0)
        recording["raw_audio_path"] = str(
            recording.get("raw_audio_path") or recording.get("filename") or ""
        )
        recording["sample_rate"] = int(recording.get("sample_rate") or 16000)
        recording["status"] = recording.get("status") or "recorded"
        if isinstance(recording.get("device_info"), dict):
            recording["device_info"] = json.dumps(
                recording["device_info"], ensure_ascii=False
            )

        values = [recording.get(column) for column in _RECORDING_COLUMNS]
        with self.transaction() as con:
            con.execute(
                f"INSERT INTO recordings ({','.join(_RECORDING_COLUMNS)}) "
                f"VALUES ({','.join('?' for _ in _RECORDING_COLUMNS)})",
                values,
            )
        return recording_id

    @_synchronized
    def update_recording(self, recording_id: str, **fields) -> None:
        fields = {key: value for key, value in fields.items() if key in _UPDATABLE}
        if not fields:
            return
        if isinstance(fields.get("device_info"), dict):
            fields["device_info"] = json.dumps(
                fields["device_info"], ensure_ascii=False
            )
        with self.transaction() as con:
            con.execute(
                "UPDATE recordings SET "
                + ", ".join(f"{key} = ?" for key in fields)
                + " WHERE id = ?",
                [*fields.values(), recording_id],
            )

    @_synchronized
    def recover_interrupted(self) -> int:
        """Called at start-up: jobs cannot survive a restart, so release their recordings."""
        with self.transaction() as con:
            failed = con.execute(
                "UPDATE recordings SET status = 'failed', error = 'Processing was interrupted; please process again.' "
                "WHERE status = 'processing'"
            ).rowcount
            con.execute(
                "UPDATE recordings SET status = 'recorded' WHERE status = 'queued'"
            )
        return failed

    @_synchronized
    def get_recording(self, recording_id: str) -> dict | None:
        row = self.connection.execute(
            "SELECT * FROM recordings WHERE id = ?", (recording_id,)
        ).fetchone()
        if row is None:
            return None
        item = _decorate_recording(dict(row))
        item["tags"] = self._recording_tags(recording_id)
        item["preview"] = self._preview_of(recording_id)
        return item

    def _preview_of(self, recording_id: str) -> str | None:
        """The same start-of-text preview that ``list_recordings`` gives (clean text, else raw)."""
        for tier in ("clean", "raw"):
            row = self.connection.execute(
                "SELECT substr(text, 1, ?) FROM transcripts WHERE recording_id = ? AND tier = ? ORDER BY id DESC LIMIT 1",
                (PREVIEW_CHARS, recording_id, tier),
            ).fetchone()
            if row is not None and row[0] is not None:
                return str(row[0])
        return None

    @_synchronized
    def delete_recording(self, recording_id: str) -> dict | None:
        """Delete a recording with its transcripts, annotations and tags.
        Returns the deleted row (so the caller can remove the audio files) or ``None``.
        """
        row = self.connection.execute(
            "SELECT * FROM recordings WHERE id = ?", (recording_id,)
        ).fetchone()
        if row is None:
            return None
        with self.transaction() as con:
            con.execute("DELETE FROM recordings WHERE id = ?", (recording_id,))
            con.execute(
                "DELETE FROM tags WHERE id NOT IN (SELECT DISTINCT tag_id FROM recording_tags)"
            )
        self._words_cache = None
        return _decorate_recording(dict(row))

    def _recording_filter(
        self, tag: str | None, status: str | None
    ) -> tuple[str, list]:
        clauses: list[str] = []
        params: list = []
        if tag:
            clauses.append(
                "r.id IN (SELECT rt.recording_id FROM recording_tags rt "
                "JOIN tags t ON t.id = rt.tag_id WHERE t.name = ?)"
            )
            params.append(tag)
        if status:
            clauses.append("r.status = ?")
            params.append(status)
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    @_synchronized
    def count_recordings(
        self, *, tag: str | None = None, status: str | None = None
    ) -> int:
        where, params = self._recording_filter(tag, status)
        return self.connection.execute(
            f"SELECT COUNT(*) FROM recordings r{where}", params
        ).fetchone()[0]

    @_synchronized
    def list_recordings(
        self,
        *,
        tag: str | None = None,
        status: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict]:
        """Newest first. ``preview`` holds only the first few hundred characters."""
        where, params = self._recording_filter(tag, status)
        preview = (
            "SELECT substr(t.text, 1, {n}) FROM transcripts t "
            "WHERE t.recording_id = r.id AND t.tier = '{tier}' ORDER BY t.id DESC LIMIT 1"
        )
        sql = (
            "SELECT r.*, COALESCE(("
            + preview.format(n=PREVIEW_CHARS, tier="clean")
            + "), ("
            + preview.format(n=PREVIEW_CHARS, tier="raw")
            + f")) AS preview FROM recordings r{where} ORDER BY r.created_at DESC, r.id"
        )
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params = [*params, int(limit), int(offset)]
        rows = [
            _decorate_recording(dict(row))
            for row in self.connection.execute(sql, params)
        ]
        tags = self._tags_for([row["id"] for row in rows])
        for row in rows:
            row["tags"] = tags.get(row["id"], [])
        return rows

    def _recording_tags(self, recording_id: str) -> list[str]:
        return [
            row[0]
            for row in self.connection.execute(
                "SELECT t.name FROM tags t JOIN recording_tags rt ON rt.tag_id = t.id "
                "WHERE rt.recording_id = ? ORDER BY t.name",
                (recording_id,),
            )
        ]

    def _tags_for(self, recording_ids: list[str]) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        for start in range(0, len(recording_ids), 500):
            batch = recording_ids[start : start + 500]
            marks = ",".join("?" for _ in batch)
            for rec_id, name in self.connection.execute(
                "SELECT rt.recording_id, t.name FROM recording_tags rt "
                f"JOIN tags t ON t.id = rt.tag_id WHERE rt.recording_id IN ({marks}) ORDER BY t.name",
                batch,
            ):
                result.setdefault(rec_id, []).append(name)
        return result

    @_synchronized
    def add_transcript(
        self,
        recording_id: str,
        text_or_tier: str,
        segments_or_text: Iterable[dict] | str | None = None,
        model_used: str | None = None,
        language: str | None = None,
        tier: str = "raw",
    ) -> int:
        """Store one transcript tier and return its id.
        Two call styles are accepted:
        ``add_transcript(id, text, segments, model, language, tier)`` and the older
        ``add_transcript(id, tier, text)``.
        """
        if isinstance(segments_or_text, str):
            tier = text_or_tier if text_or_tier in TIERS else tier
            text = segments_or_text
            segments: Iterable[dict] = []
        else:
            text = text_or_tier
            segments = segments_or_text or []
        if tier not in TIERS:
            raise ValueError(f"unknown transcript tier: {tier}")
        model_used = model_used or "legacy"

        with self.transaction() as con:
            cursor = con.execute(
                "INSERT INTO transcripts (recording_id,tier,text,language_detected,created_at,model_used) "
                "VALUES (?,?,?,?,?,?)",
                (recording_id, tier, nfc(text), language, _now(), model_used),
            )
            transcript_id = cursor.lastrowid or 0  # always set after an INSERT
            con.executemany(
                "INSERT INTO transcript_segments (transcript_id,start_ms,end_ms,text,confidence) VALUES (?,?,?,?,?)",
                [
                    (
                        transcript_id,
                        int(round(segment["start"] * 1000)),
                        int(round(segment["end"] * 1000)),
                        nfc(segment["text"]),
                        segment.get("confidence"),
                    )
                    for segment in segments
                ],
            )
        self._words_cache = None
        return transcript_id

    @_synchronized
    def clear_transcripts(self, recording_id: str) -> int:
        """Delete every transcript tier of a recording (used before re-processing)."""
        with self.transaction() as con:
            removed = con.execute(
                "DELETE FROM transcripts WHERE recording_id = ?", (recording_id,)
            ).rowcount
        self._words_cache = None
        return removed

    @_synchronized
    def get_transcripts(self, recording_id: str) -> dict:
        con = self.connection
        result: dict[str, dict] = {}
        for transcript in con.execute(
            "SELECT * FROM transcripts WHERE recording_id = ? ORDER BY id",
            (recording_id,),
        ).fetchall():
            row = dict(transcript)
            tid = transcript["id"]
            row["segments"] = [
                dict(segment)
                for segment in con.execute(
                    "SELECT start_ms,end_ms,text,confidence FROM transcript_segments "
                    "WHERE transcript_id = ? ORDER BY id",
                    (tid,),
                )
            ]
            row["fillers"] = [
                dict(item)
                for item in con.execute(
                    "SELECT start_ms,end_ms,filler_text,filler_type,seg_index,start_char,end_char "
                    "FROM filler_annotations WHERE transcript_id = ? ORDER BY start_ms, id",
                    (tid,),
                )
            ]
            row["stammers"] = [
                dict(item)
                for item in con.execute(
                    "SELECT start_ms,end_ms,pattern_type,raw_text,seg_index,start_char,end_char "
                    "FROM stammer_annotations WHERE transcript_id = ? ORDER BY start_ms, id",
                    (tid,),
                )
            ]
            result[transcript["tier"]] = row
        return TranscriptMap(result)

    @_synchronized
    def add_annotations(
        self, transcript_id: int, fillers: Iterable[dict], stammers: Iterable[dict]
    ) -> None:
        with self.transaction() as con:
            con.executemany(
                "INSERT INTO filler_annotations "
                "(transcript_id,start_ms,end_ms,filler_text,filler_type,seg_index,start_char,end_char) "
                "VALUES (?,?,?,?,?,?,?,?)",
                [
                    (
                        transcript_id,
                        int(item["start_ms"]),
                        int(item["end_ms"]),
                        item["text"],
                        item["type"],
                        item.get("segment"),
                        item.get("start_char"),
                        item.get("end_char"),
                    )
                    for item in fillers
                ],
            )
            con.executemany(
                "INSERT INTO stammer_annotations "
                "(transcript_id,start_ms,end_ms,pattern_type,raw_text,seg_index,start_char,end_char) "
                "VALUES (?,?,?,?,?,?,?,?)",
                [
                    (
                        transcript_id,
                        int(item["start_ms"]),
                        int(item["end_ms"]),
                        item["type"],
                        item["text"],
                        item.get("segment"),
                        item.get("start_char"),
                        item.get("end_char"),
                    )
                    for item in stammers
                ],
            )

    @staticmethod
    def clean_tag(name: str) -> str:
        cleaned = " ".join(str(name).split())
        if not cleaned:
            raise ValueError("tag name is empty")
        if len(cleaned) > 40:
            raise ValueError("tag name is too long (max 40 characters)")
        return cleaned

    @_synchronized
    def add_tag(self, name: str) -> int:
        name = self.clean_tag(name)
        with self.transaction() as con:
            existing = con.execute(
                "SELECT id FROM tags WHERE name = ?", (name,)
            ).fetchone()
            if existing:
                return existing[0]
            return int(
                con.execute("INSERT INTO tags (name) VALUES (?)", (name,)).lastrowid
                or 0
            )

    @_synchronized
    def tag_recording(self, recording_id: str, tag_name: str) -> None:
        if (
            self.connection.execute(
                "SELECT 1 FROM recordings WHERE id = ?", (recording_id,)
            ).fetchone()
            is None
        ):
            raise LookupError(f"recording not found: {recording_id}")
        with self.transaction() as con:
            tag_id = self.add_tag(tag_name)
            con.execute(
                "INSERT OR IGNORE INTO recording_tags (recording_id, tag_id) VALUES (?, ?)",
                (recording_id, tag_id),
            )

    @_synchronized
    def untag_recording(self, recording_id: str, tag_name: str) -> None:
        with self.transaction() as con:
            con.execute(
                "DELETE FROM recording_tags WHERE recording_id = ? AND tag_id = "
                "(SELECT id FROM tags WHERE name = ?)",
                (recording_id, " ".join(str(tag_name).split())),
            )
            con.execute(
                "DELETE FROM tags WHERE id NOT IN (SELECT DISTINCT tag_id FROM recording_tags)"
            )

    @_synchronized
    def list_tags(self) -> list[str]:
        return [
            row[0]
            for row in self.connection.execute("SELECT name FROM tags ORDER BY name")
        ]

    @_synchronized
    def list_tags_with_counts(self) -> list[dict]:
        return [
            {"name": row[0], "count": row[1]}
            for row in self.connection.execute(
                "SELECT t.name, COUNT(rt.recording_id) FROM tags t "
                "LEFT JOIN recording_tags rt ON rt.tag_id = t.id GROUP BY t.id ORDER BY t.name"
            )
        ]

    @_synchronized
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.connection.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row else default

    @_synchronized
    def set_setting(self, key: str, value: str) -> None:
        self.set_many_settings({key: value})

    @_synchronized
    def get_all_settings(self) -> dict[str, str]:
        return {
            row[0]: row[1]
            for row in self.connection.execute("SELECT key, value FROM settings")
        }

    @_synchronized
    def set_many_settings(self, settings: dict[str, str]) -> None:
        with self.transaction() as con:
            con.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                [(key, str(value)) for key, value in settings.items()],
            )

    @_synchronized
    def statistics(self) -> dict:
        con = self.connection
        total, duration, done, failed = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(duration_seconds), 0), "
            "COALESCE(SUM(status = 'done'), 0), COALESCE(SUM(status = 'failed'), 0) FROM recordings"
        ).fetchone()
        total_fillers = con.execute(
            "SELECT COUNT(*) FROM filler_annotations"
        ).fetchone()[0]
        total_stammers = con.execute(
            "SELECT COUNT(*) FROM stammer_annotations"
        ).fetchone()[0]

        filler_frequency = [
            {"text": row[0], "count": row[1]}
            for row in con.execute(
                "SELECT lower(filler_text) AS f, COUNT(*) AS n FROM filler_annotations "
                "GROUP BY f ORDER BY n DESC, f LIMIT 10"
            )
        ]
        daily_activity = [
            {"date": row[0], "count": row[1], "duration": row[2]}
            for row in con.execute(
                "SELECT DATE(created_at, 'localtime') AS day, COUNT(*), COALESCE(SUM(duration_seconds), 0) "
                "FROM recordings WHERE DATE(created_at, 'localtime') >= DATE('now', 'localtime', '-29 days') "
                "GROUP BY day ORDER BY day"
            )
        ]
        languages = [
            {"language": row[0], "count": row[1]}
            for row in con.execute(
                "SELECT COALESCE(NULLIF(language, ''), 'unknown') AS lang, COUNT(*) AS n "
                "FROM recordings GROUP BY lang ORDER BY n DESC, lang"
            )
        ]
        return {
            "total_recordings": total,
            "recording_count": total,
            "total_duration_seconds": duration,
            "total_duration": duration,
            "average_duration_seconds": (duration / total) if total else 0,
            "completed": done,
            "failed": failed,
            "total_fillers": total_fillers,
            "total_stammers": total_stammers,
            "filler_frequency": filler_frequency,
            "daily_activity": daily_activity,
            "top_words": self._top_words(20),
            "languages": languages,
            "language_distribution": {
                item["language"]: item["count"] for item in languages
            },
        }

    def _top_words(self, limit: int, scan_limit: int = 3000) -> list[dict]:
        """Most frequent non-stop words of the newest clean transcripts (streamed, cached)."""
        signature = tuple(
            self.connection.execute(
                "SELECT COUNT(*), COALESCE(MAX(id), 0) FROM transcripts WHERE tier = 'clean'"
            ).fetchone()
        )
        if self._words_cache and self._words_cache[0] == signature:
            return self._words_cache[1][:limit]
        counter: Counter[str] = Counter()
        cursor = self.connection.execute(
            "SELECT text FROM transcripts WHERE tier = 'clean' ORDER BY id DESC LIMIT ?",
            (scan_limit,),
        )
        for (text,) in cursor:
            counter.update(
                word
                for word in TOKEN_RE.findall(text.casefold())
                if len(word) > 1 and word not in STOP_WORDS and not word.isdigit()
            )
        words = [
            {"word": word, "count": count} for word, count in counter.most_common(50)
        ]
        self._words_cache = (signature, words)
        return words[:limit]

    @_synchronized
    def restore_from(self, backup_path: Path | str) -> None:
        """Replace the contents of this database with the backup at ``backup_path``."""
        source = sqlite3.connect(
            f"{Path(backup_path).resolve().as_uri()}?mode=ro", uri=True
        )
        try:
            source.backup(self.connection)
        finally:
            source.close()
        self.connection.row_factory = sqlite3.Row
        self._configure()
        self._init_schema()
        self._words_cache = None

    @_synchronized
    def integrity_check(self) -> list[str]:
        """Run SQLite's integrity check; ``["ok"]`` means healthy."""
        return [row[0] for row in self.connection.execute("PRAGMA integrity_check")]

    @classmethod
    def open_or_quarantine(cls, path: Path | str) -> tuple[Database, str | None]:
        """Open the database; if the file is damaged move it aside and start afresh.

        Returns ``(database, warning)``; ``warning`` names the quarantined file.
        """
        path = Path(path)
        try:
            return cls(path), None
        except sqlite3.DatabaseError as error:
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            moved = path.with_name(f"{path.name}.corrupt-{stamp}")
            logger.error(
                "Database %s is damaged (%s); moving it to %s", path, error, moved
            )
            path.replace(moved)
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(path) + suffix)
                if sidecar.exists():
                    sidecar.replace(Path(str(moved) + suffix))
            warning = (
                f"The database file was damaged and has been moved to {moved.name}. "
                "A new empty database was created; you can restore a backup in Settings."
            )
            return cls(path), warning
