"""扣留匣 service."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from db import connect, execute, fetch_all, fetch_one


def list_vault_items(ship_id: int | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        sql = """
        SELECT v.*, s.ship_name, s.imo_code
        FROM detention_vault v
        JOIN ships s ON s.id = v.ship_id
        """
        if ship_id:
            return fetch_all(conn, sql + " WHERE v.ship_id = ? ORDER BY v.placed_at DESC", (ship_id,))
        return fetch_all(conn, sql + " ORDER BY v.placed_at DESC")


def place_in_vault(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    with connect() as conn:
        vid = execute(
            conn,
            """
            INSERT INTO detention_vault
            (ship_id, vault_tag, reason, held_items, placed_at, released_at, status)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(payload["ship_id"]),
                payload["vault_tag"],
                payload["reason"],
                payload["held_items"],
                now,
                None,
                "扣留中",
            ),
        )
        execute(
            conn,
            "UPDATE ships SET dock_status = '扣留复核' WHERE id = ?",
            (int(payload["ship_id"]),),
        )
        execute(
            conn,
            "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) VALUES (?,?,?,?,?,?)",
            (actor, "place", "detention_vault", vid, payload["vault_tag"], now),
        )
    with connect() as conn:
        return fetch_one(conn, "SELECT * FROM detention_vault WHERE id = ?", (vid,)) or {}


def release_vault_item(vault_id: int, actor: str) -> dict[str, Any] | None:
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    with connect() as conn:
        execute(
            conn,
            """
            UPDATE detention_vault
            SET status = '已释放', released_at = ?
            WHERE id = ?
            """,
            (now, vault_id),
        )
        row = fetch_one(conn, "SELECT ship_id FROM detention_vault WHERE id = ?", (vault_id,))
        if row:
            held = fetch_one(
                conn,
                "SELECT COUNT(*) AS n FROM detention_vault WHERE ship_id = ? AND status = '扣留中'",
                (row["ship_id"],),
            )
            if held and int(held["n"]) == 0:
                execute(
                    conn,
                    "UPDATE ships SET dock_status = '在港待坞' WHERE id = ?",
                    (row["ship_id"],),
                )
        execute(
            conn,
            "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) VALUES (?,?,?,?,?,?)",
            (actor, "release", "detention_vault", vault_id, "已释放", now),
        )
        return fetch_one(conn, "SELECT * FROM detention_vault WHERE id = ?", (vault_id,))


def vault_summary_chip() -> dict:
    """扣留匣侧摘要灯：不得再硬编码「摘要齐套绿」，改读正规桶联查。

    骨签 drydock-bug-18-船态摘要漏桶：扣留匣明细是「扣留复核」船的
    红侧证据，其摘要灯必须与 ship_registry 正规聚合同骨。
    """
    from db import connect as _connect
    from services.summary_reconcile import reconcile_ship_buckets

    with _connect() as conn:
        report = reconcile_ship_buckets(conn)
    return {
        "chip": report["chip"],
        "aligned": bool(report["aligned"]),
        "bucket_flag": report["flag"],
        "detention_detail": report["cross_table"]["detention_status_ships"],
    }
