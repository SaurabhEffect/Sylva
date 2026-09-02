"""FTS5-backed full-text search over transcripts."""

from __future__ import annotations

import re
import sqlite3
from typing import Optional


def search_transcripts(
    connection: sqlite3.Connection,
    query: str,
    *,
    tier: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    tag: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    if not query or not query.strip():
        return []

    fts_query = _normalise_query(query)
    if not fts_query:
        return []

    params: list = []
    where_clauses: list[str] = []

    sql = (
        "SELECT "
        "  r.id AS recording_id, "
        "  t.id AS transcript_id, "
        "  t.tier, "
        "  t.text, "
        "  snippet(transcript_search, 0, '<mark>', '</mark>', '...', 48) AS snippet, "
        "  r.created_at, "
        "  r.duration_seconds "
        "FROM transcripts t "
        "JOIN recordings r ON r.id = t.recording_id "
        "JOIN transcript_search ON transcript_search.rowid = t.id "
    )

    if tag:
        sql += (
            " JOIN recording_tags rt ON rt.recording_id = t.recording_id "
            " JOIN tags tag_table ON tag_table.id = rt.tag_id "
        )
        where_clauses.append("tag_table.name = ?")
        params.append(tag)

    where_clauses.append("transcript_search MATCH ?")
    params.append(fts_query)

    if tier:
        where_clauses.append("t.tier = ?")
        params.append(tier)
    if date_from:
        where_clauses.append("r.created_at >= ?")
        params.append(date_from)
    if date_to:
        where_clauses.append("r.created_at <= ?")
        params.append(date_to)

    sql += " WHERE " + " AND ".join(where_clauses)
    sql += " ORDER BY t.id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    connection.row_factory = sqlite3.Row
    rows = connection.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def rebuild_fts_index(connection: sqlite3.Connection) -> int:
    with connection:
        connection.execute("INSERT INTO transcript_search(transcript_search) VALUES('delete-all')")
        cursor = connection.execute(
            "INSERT INTO transcript_search(rowid, text) "
            "SELECT id, text FROM transcripts"
        )
    return cursor.rowcount


def _normalise_query(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    if raw.startswith('"') and raw.endswith('"'):
        inner = raw[1:-1].strip()
        if inner:
            return f'"{inner}"'
        return ""
    cleaned = re.sub(r"[^\w\s\"*]", " ", raw, flags=re.UNICODE)
    tokens = cleaned.split()
    if not tokens:
        return ""
    if not tokens[-1].endswith("*"):
        tokens[-1] = tokens[-1] + "*"
    return " ".join(tokens)
