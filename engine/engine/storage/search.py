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
        "  ts.recording_id, "
        "  ts.transcript_id, "
        "  ts.tier, "
        "  snippet(transcript_search, 3, '<mark>', '</mark>', '…', 48) AS snippet, "
        "  rank, "
        "  r.created_at, "
        "  r.duration_seconds "
        "FROM transcript_search ts "
        "JOIN recordings r ON r.id = ts.recording_id "
    )

    if tag:
        sql += (
            "JOIN recording_tags rt ON rt.recording_id = ts.recording_id "
            "JOIN tags t ON t.id = rt.tag_id "
        )
        where_clauses.append("t.name = ?")
        params.append(tag)

    where_clauses.append("transcript_search MATCH ?")
    params.append(fts_query)

    if tier:
        where_clauses.append("ts.tier = ?")
        params.append(tier)
    if date_from:
        where_clauses.append("r.created_at >= ?")
        params.append(date_from)
    if date_to:
        where_clauses.append("r.created_at <= ?")
        params.append(date_to)

    sql += " WHERE " + " AND ".join(where_clauses)
    sql += " ORDER BY rank LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    connection.row_factory = sqlite3.Row
    rows = connection.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def rebuild_fts_index(connection: sqlite3.Connection) -> int:
    with connection:
        connection.execute("INSERT INTO transcript_search(transcript_search) VALUES('delete-all')")
        cursor = connection.execute(
            "INSERT INTO transcript_search(rowid, recording_id, transcript_id, tier, text) "
            "SELECT id, recording_id, id, tier, text FROM transcripts"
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
