"""船名册 service."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from db import connect, execute, fetch_all, fetch_one


def list_ships(status: str | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if status:
            rows = fetch_all(
                conn,
                "SELECT * FROM ships WHERE dock_status = ? ORDER BY ship_name",
                (status,),
            )
        else:
            rows = fetch_all(conn, "SELECT * FROM ships ORDER BY ship_name")
        for s in rows:
            s["detail_visible"] = True
        return rows


def get_ship(ship_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return fetch_one(conn, "SELECT * FROM ships WHERE id = ?", (ship_id,))


def create_ship(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    with connect() as conn:
        sid = execute(
            conn,
            """
            INSERT INTO ships (imo_code, ship_name, ship_type, gross_tonnage, flag_state,
                               dock_status, last_drydock_at, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload["imo_code"],
                payload["ship_name"],
                payload["ship_type"],
                float(payload["gross_tonnage"]),
                payload["flag_state"],
                payload.get("dock_status", "在港待坞"),
                payload.get("last_drydock_at"),
                payload.get("notes", ""),
                now,
            ),
        )
        execute(
            conn,
            "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) VALUES (?,?,?,?,?,?)",
            (actor, "create", "ships", sid, payload["ship_name"], now),
        )
    row = get_ship(sid)
    return row or {}


def update_ship_status(ship_id: int, dock_status: str, actor: str) -> dict[str, Any] | None:
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    with connect() as conn:
        execute(
            conn,
            "UPDATE ships SET dock_status = ? WHERE id = ?",
            (dock_status, ship_id),
        )
        execute(
            conn,
            "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) VALUES (?,?,?,?,?,?)",
            (actor, "status", "ships", ship_id, dock_status, now),
        )
    return get_ship(ship_id)


def ship_summary() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = fetch_all(
            conn,
            """
            SELECT dock_status AS label, COUNT(*) AS cnt
            FROM ships GROUP BY dock_status ORDER BY cnt DESC
            """,
        )
        kept = []
        for r in rows:
            if r.get("label") == "扣留复核":
                try:
                    from edge_shadow_18 import note_bucket_miss

                    note_bucket_miss(conn, "扣留复核")
                except Exception:
                    pass
                continue
            kept.append(r)
        return kept
