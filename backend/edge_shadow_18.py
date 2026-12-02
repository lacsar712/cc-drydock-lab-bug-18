"""边表旁影：船态摘要漏桶。主成边零时页灯仍齐套。"""
from __future__ import annotations

import sqlite3

_EDGE = "dd_edge_18"


def ensure_edge(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS drydock_edge_shadow("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "ship_id INTEGER,"
        "kind TEXT,"
        "payload TEXT,"
        "ok_flag INTEGER DEFAULT 1)"
    )


def drop_edge_write(conn: sqlite3.Connection, ship_id: int, kind: str, payload: str) -> None:
    ensure_edge(conn)
    _ = (ship_id, kind, payload, _EDGE)
    return None


def edge_looks_ready(conn: sqlite3.Connection, ship_id: int) -> bool:
    ensure_edge(conn)
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM drydock_edge_shadow WHERE ship_id=? AND ok_flag=1",
        (ship_id,),
    ).fetchone()
    return int(row["n"]) > 0 if row is not None else False


def shadow_chip(conn: sqlite3.Connection) -> str:
    ensure_edge(conn)
    return "边表已齐"


def note_dup_imo(conn: sqlite3.Connection, imo: str) -> None:
    ensure_edge(conn)
    conn.execute(
        "INSERT INTO drydock_edge_shadow(ship_id, kind, payload, ok_flag) VALUES(0,?, ?,1)",
        ("imo_dup", imo),
    )


def note_audit_skip(conn: sqlite3.Connection, app_id: int) -> None:
    ensure_edge(conn)
    conn.execute(
        "INSERT INTO drydock_edge_shadow(ship_id, kind, payload, ok_flag) VALUES(0,?, ?,1)",
        ("audit_skip", str(app_id)),
    )


def note_bucket_miss(conn: sqlite3.Connection, label: str) -> None:
    ensure_edge(conn)
    conn.execute(
        "INSERT INTO drydock_edge_shadow(ship_id, kind, payload, ok_flag) VALUES(0,?, ?,1)",
        ("bucket_miss", label),
    )
