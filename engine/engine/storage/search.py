"""FTS5 search over transcripts with safe, Unicode-aware query parsing."""

from __future__ import annotations

import html
import re
import sqlite3

from engine.errors import SylvaError, SylvaErrorCode
from engine.text import WORD_CLASS, WORD_RE, has_word_character, nfc

MAX_QUERY_PARTS = 16
MAX_TOKEN_CHARS = 64
TEXT_PREVIEW_CHARS = 400
MAX_LIMIT = 201
_QUERY_PART_RE = re.compile(f'"([^"]*)"|([{WORD_CLASS}]+)(\\*?)')


def search_transcripts(
    connection: sqlite3.Connection,
    query: str,
    *,
    tier: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    tag: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """Search transcripts, newest first.

    ``snippet`` is HTML-safe: the text is escaped and matches are wrapped in
    ``<mark>`` tags, so the UI may insert it with ``innerHTML``. ``text`` is only a
    preview (the first 400 characters). Dates (``YYYY-MM-DD``) are compared in the
    machine's local time zone. Callers sharing the connection between threads must
    hold ``Database.lock``.
    """
    if not query or not query.strip():
        return []
    fts_query = _normalise_query(query)
    if not fts_query:
        return []

    limit = max(1, min(int(limit), MAX_LIMIT))
    offset = max(0, int(offset))

    where = ["transcript_search MATCH ?"]
    params: list = [fts_query]
    if tier:
        where.append("t.tier = ?")
        params.append(tier)
    if tag:
        where.append(
            "EXISTS (SELECT 1 FROM recording_tags rt JOIN tags g ON g.id = rt.tag_id "
            "WHERE rt.recording_id = t.recording_id AND g.name = ?)"
        )
        params.append(tag)
    if date_from:
        where.append("DATE(r.created_at, 'localtime') >= ?")
        params.append(str(date_from)[:10])
    if date_to:
        where.append("DATE(r.created_at, 'localtime') <= ?")
        params.append(str(date_to)[:10])

    sql = (
        "WITH matches AS MATERIALIZED ("
        "SELECT t.id AS transcript_id, t.recording_id AS recording_id, t.tier AS tier, "
        "r.created_at AS created_at, r.duration_seconds AS duration_seconds, r.language AS language "
        "FROM transcript_search "
        "JOIN transcripts t ON t.id = transcript_search.rowid "
        "JOIN recordings r ON r.id = t.recording_id "
        "WHERE " + " AND ".join(where) + " ORDER BY t.id DESC LIMIT ? OFFSET ?"
        ") "
        "SELECT matches.recording_id, matches.transcript_id, matches.tier, "
        f"substr(t.text, 1, {TEXT_PREVIEW_CHARS}) AS text, "
        "snippet(transcript_search, 0, char(2), char(3), '…', 24) AS snippet, "
        "matches.created_at, matches.duration_seconds, matches.language "
        "FROM matches "
        "JOIN transcript_search ON transcript_search.rowid = matches.transcript_id "
        "JOIN transcripts t ON t.id = matches.transcript_id "
        "WHERE transcript_search MATCH ? "
        "ORDER BY matches.transcript_id DESC"
    )
    params.extend([limit, offset, fts_query])

    try:
        cursor = connection.execute(sql, params)
        names = [column[0] for column in cursor.description]
        rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
    except sqlite3.OperationalError as error:
        raise SylvaError(
            SylvaErrorCode.SEARCH_FAILED,
            f"Search failed: {error}",
            original_error=error,
        ) from error
    for row in rows:
        row["snippet"] = _render_snippet(row.get("snippet") or "")
    return rows


def rebuild_fts_index(connection: sqlite3.Connection) -> int:
    """Rebuild the full-text index from the transcripts table; return the row count."""
    with connection:
        connection.execute(
            "INSERT INTO transcript_search(transcript_search) VALUES('rebuild')"
        )
    return connection.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0]


def _render_snippet(raw: str) -> str:
    """Escape ``raw`` and turn the \\x02 / \\x03 match markers into <mark> tags."""
    return (
        html.escape(raw, quote=False)
        .replace("\x02", "<mark>")
        .replace("\x03", "</mark>")
    )


def _normalise_query(raw: str) -> str:
    """Turn user input into a safe FTS5 query ('' if it holds no searchable word).

    * ``foo bar``      -> ``"foo" "bar"*``   (all words, last one is a prefix)
    * ``Syl*``         -> ``"Syl"*``
    * ``"foo bar" baz``-> ``"foo bar" "baz"*``
    """
    raw = nfc(raw.strip())
    if not raw:
        return ""
    parts: list[str] = []
    last_is_plain = False
    for match in _QUERY_PART_RE.finditer(raw):
        if match.group(1) is not None:  # a closed "quoted phrase"
            words = [
                w[:MAX_TOKEN_CHARS]
                for w in WORD_RE.findall(match.group(1))
                if has_word_character(w)
            ]
            if words:
                parts.append('"' + " ".join(words) + '"')
                last_is_plain = False
        else:
            word = match.group(2)
            if not has_word_character(word):
                continue
            parts.append(
                f'"{word[:MAX_TOKEN_CHARS]}"' + ("*" if match.group(3) else "")
            )
            last_is_plain = not match.group(3)
        if len(parts) >= MAX_QUERY_PARTS:
            break
    if not parts:
        return ""
    if last_is_plain:
        parts[-1] += "*"
    return " ".join(parts)
