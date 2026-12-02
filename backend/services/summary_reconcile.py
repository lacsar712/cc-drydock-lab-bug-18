"""船态摘要正规聚合 + 跨表影子对账。

骨签：drydock-bug-18-船态摘要漏桶

工程形态（已定边）
------------------
1. 完整 ``dock_status`` 桶名册物化进正式桶表 ``ship_status_bucket_roster``
   （五个法定桶：在港待坞 / 坞内检修 / 适航待证 / 扣留复核 / 已出坞）。
   摘要读口 ``ship_summary`` 只经名册 LEFT JOIN 实时 ``GROUP BY`` 计数，
   法定桶缺数据补 0 —— 「GROUP BY 漏桶」在聚合结构上不再可能。
2. 名册刷新带「拒回刷」闸：任何用残缺集合替换法定名册的请求抛
   :class:`RosterRefreshRejected`；法定桶只幂等 upsert、永不删除。
3. 每次联查把桶快照写入坞检快照表 ``dock_bucket_snapshot``，并把对账判定以
   ``sum_joint_check`` 写入历史旁层 ``drydock_edge_shadow``（同事务）。
   ``paint_18`` / ``edge_shadow_18`` 只是历史旁层兼容口，摘要读口绝不并轨
   到它们的绿旗 —— 绿只能由本模块的跨表联查得出。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

BONE = "drydock-bug-18-船态摘要漏桶"
SLUG = "dd_b_sum_18"
DETENTION_LABEL = "扣留复核"

#: 完整状态桶名册（与 _gen_assets 状态灯、seed 词表一致）。
CANONICAL_DOCK_STATUSES: tuple[str, ...] = (
    "在港待坞",
    "坞内检修",
    "适航待证",
    "扣留复核",
    "已出坞",
)

ROSTER_TABLE = "ship_status_bucket_roster"
SNAPSHOT_TABLE = "dock_bucket_snapshot"
EDGE_TABLE = "drydock_edge_shadow"


class RosterRefreshRejected(RuntimeError):
    """残缺桶集合试图回刷正式桶名册（拒回刷）。"""


def _now() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {ROSTER_TABLE} (
            label TEXT PRIMARY KEY,
            ord INTEGER NOT NULL,
            canonical INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {SNAPSHOT_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            captured_at TEXT NOT NULL,
            bone TEXT NOT NULL,
            label TEXT NOT NULL,
            cnt INTEGER NOT NULL,
            roster_complete INTEGER NOT NULL,
            verdict TEXT NOT NULL
        )
        """
    )
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {EDGE_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ship_id INTEGER,
            kind TEXT,
            payload TEXT,
            ok_flag INTEGER DEFAULT 1
        )
        """
    )


def fetch_roster(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_tables(conn)
    rows = conn.execute(
        f"SELECT label, ord, canonical, updated_at FROM {ROSTER_TABLE} "
        f"ORDER BY ord ASC, label ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def materialize_roster(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """把完整法定桶名册（含库中实际出现的非法定状态）幂等物化进正式桶表。

    只 upsert / 增补，不删除任何桶 —— 这是「拒回刷」的底座。
    """
    ensure_tables(conn)
    now = _now()
    for ord_idx, label in enumerate(CANONICAL_DOCK_STATUSES):
        conn.execute(
            f"INSERT INTO {ROSTER_TABLE}(label, ord, canonical, updated_at) "
            f"VALUES (?, ?, 1, ?) "
            f"ON CONFLICT(label) DO UPDATE SET "
            f"ord = excluded.ord, canonical = 1, updated_at = excluded.updated_at",
            (label, ord_idx, now),
        )

    max_ord = len(CANONICAL_DOCK_STATUSES)
    if _table_exists(conn, "ships"):
        rows = conn.execute(
            "SELECT DISTINCT dock_status AS label FROM ships "
            "WHERE dock_status IS NOT NULL AND dock_status <> ''"
        ).fetchall()
        for r in rows:
            label = str(r["label"])
            if label in CANONICAL_DOCK_STATUSES:
                continue
            conn.execute(
                f"INSERT INTO {ROSTER_TABLE}(label, ord, canonical, updated_at) "
                f"VALUES (?, ?, 0, ?) "
                f"ON CONFLICT(label) DO UPDATE SET updated_at = excluded.updated_at",
                (label, max_ord, now),
            )
            max_ord += 1
    return fetch_roster(conn)


def refresh_roster_with_guard(
    conn: sqlite3.Connection, proposed_labels: list[str] | tuple[str, ...]
) -> dict[str, Any]:
    """用外部给定桶集合刷新名册；缺任一法定桶即拒回刷。

    被拒时先在影子旁层留 ``roster_refresh_rejected`` 痕，再抛
    :class:`RosterRefreshRejected`，且不改动名册。
    """
    ensure_tables(conn)
    proposed = [str(x) for x in proposed_labels]
    proposed_set = set(proposed)
    missing = [label for label in CANONICAL_DOCK_STATUSES if label not in proposed_set]
    if missing:
        try:
            conn.execute(
                f"INSERT INTO {EDGE_TABLE}(ship_id, kind, payload, ok_flag) "
                f"VALUES (0, 'roster_refresh_rejected', ?, 0)",
                (
                    json.dumps(
                        {"bone": BONE, "missing": missing, "proposed": proposed},
                        ensure_ascii=False,
                    ),
                ),
            )
        except sqlite3.Error:
            pass
        raise RosterRefreshRejected(f"桶名册回刷被拒：缺少法定桶 {missing}")

    roster = materialize_roster(conn)
    existing = {str(r["label"]) for r in roster}
    now = _now()
    extra_ord = max([int(r["ord"]) for r in roster] + [-1]) + 1
    for label in proposed:
        if label in existing or label in CANONICAL_DOCK_STATUSES:
            continue
        conn.execute(
            f"INSERT INTO {ROSTER_TABLE}(label, ord, canonical, updated_at) "
            f"VALUES (?, ?, 0, ?)",
            (label, extra_ord, now),
        )
        extra_ord += 1
    return {"accepted": True, "roster": fetch_roster(conn)}


def formal_buckets(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """正式摘要读口：名册 LEFT JOIN 实时分组计数，缺桶补 0，结构上不漏桶。"""
    materialize_roster(conn)
    rows = conn.execute(
        f"""
        SELECT r.label AS label,
               r.ord AS ord,
               r.canonical AS canonical,
               COALESCE(c.cnt, 0) AS cnt
        FROM {ROSTER_TABLE} r
        LEFT JOIN (
            SELECT dock_status AS label, COUNT(*) AS cnt
            FROM ships
            WHERE dock_status IS NOT NULL AND dock_status <> ''
            GROUP BY dock_status
        ) c ON c.label = r.label
        ORDER BY r.ord ASC, r.label ASC
        """
    ).fetchall()
    return [
        {
            "label": r["label"],
            "cnt": int(r["cnt"]),
            "ord": int(r["ord"]),
            "canonical": int(r["canonical"]),
        }
        for r in rows
    ]


def formal_summary_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """``ship_summary`` 的正规聚合返回形状（保持旧契约 label/cnt）。"""
    return [{"label": b["label"], "cnt": b["cnt"]} for b in formal_buckets(conn)]


def _scalar(
    conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()
) -> int:
    try:
        row = conn.execute(sql, params).fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0


def _chip(complete: bool, missing: list[str], detention: int, mismatches: list[dict]) -> str:
    if complete:
        if detention > 0:
            return f"摘要桶齐（含{DETENTION_LABEL} {detention}）"
        return "摘要桶齐"
    holes = missing or [m["label"] for m in mismatches]
    return "摘要漏桶：" + "、".join(holes)


def reconcile_ship_buckets(conn: sqlite3.Connection) -> dict[str, Any]:
    """跨表账实联查：船名册 GROUP BY ↔ 正式桶摘要 ↔ 扣留匣。

    同事务内物化坞检快照并写影子对账判定；返回的 ``chip`` 是唯一权威页灯文案。
    """
    ensure_tables(conn)
    now = _now()
    buckets = formal_buckets(conn)

    if _table_exists(conn, "ships"):
        raw_rows = conn.execute(
            "SELECT dock_status AS label, COUNT(*) AS n FROM ships "
            "WHERE dock_status IS NOT NULL AND dock_status <> '' "
            "GROUP BY dock_status"
        ).fetchall()
    else:
        raw_rows = []
    raw = {str(r["label"]): int(r["n"]) for r in raw_rows}

    summary_map = {b["label"]: int(b["cnt"]) for b in buckets}
    missing_buckets = [label for label in raw if label not in summary_map]
    count_mismatches = [
        {
            "label": label,
            "detail_count": n,
            "summary_count": summary_map.get(label, 0),
        }
        for label, n in raw.items()
        if summary_map.get(label, 0) != n
    ]

    ships_total = sum(raw.values())
    summary_total = sum(summary_map.values())
    detention_status_ships = int(raw.get(DETENTION_LABEL, 0))

    if _table_exists(conn, "detention_vault"):
        vault_open = _scalar(
            conn, "SELECT COUNT(*) FROM detention_vault WHERE status = '扣留中'"
        )
        vault_status_drift = _scalar(
            conn,
            """
            SELECT COUNT(*) FROM detention_vault v
            JOIN ships s ON s.id = v.ship_id
            WHERE v.status = '扣留中' AND s.dock_status <> ?
            """,
            (DETENTION_LABEL,),
        )
        detention_without_open_vault = _scalar(
            conn,
            """
            SELECT COUNT(*) FROM ships s
            WHERE s.dock_status = ?
              AND NOT EXISTS (
                  SELECT 1 FROM detention_vault v
                  WHERE v.ship_id = s.id AND v.status = '扣留中'
              )
            """,
            (DETENTION_LABEL,),
        )
    else:
        vault_open = vault_status_drift = detention_without_open_vault = 0

    summary_complete = (
        not missing_buckets
        and not count_mismatches
        and ships_total == summary_total
    )
    flag = "bucket_complete" if summary_complete else "bucket_missing"
    chip = _chip(summary_complete, missing_buckets, detention_status_ships, count_mismatches)

    cross_table = {
        "ships_total": ships_total,
        "summary_total": summary_total,
        "detention_status_ships": detention_status_ships,
        "vault_open": vault_open,
        "vault_status_drift": vault_status_drift,
        "detention_without_open_vault": detention_without_open_vault,
        "cross_table_ok": vault_status_drift == 0,
    }

    report = {
        "bone": BONE,
        "slug": SLUG,
        "captured_at": now,
        "flag": flag,
        "aligned": bool(summary_complete),
        "summary_complete": bool(summary_complete),
        "chip": chip,
        "missing_buckets": missing_buckets,
        "count_mismatches": count_mismatches,
        "buckets": buckets,
        "roster": [b["label"] for b in buckets],
        "cross_table": cross_table,
    }

    # 坞检快照表：每个正式桶一行计数快照（物化名册 + 当次账实）。
    verdict = "complete" if summary_complete else "missing"
    conn.executemany(
        f"INSERT INTO {SNAPSHOT_TABLE}(captured_at, bone, label, cnt, "
        f"roster_complete, verdict) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (now, BONE, b["label"], int(b["cnt"]), 1 if summary_complete else 0, verdict)
            for b in buckets
        ],
    )
    # 影子旁层：同事务留联查判定（payload 含桶级与跨表证据）。
    conn.execute(
        f"INSERT INTO {EDGE_TABLE}(ship_id, kind, payload, ok_flag) "
        f"VALUES (0, 'sum_joint_check', ?, ?)",
        (
            json.dumps(
                {
                    "bone": BONE,
                    "flag": flag,
                    "chip": chip,
                    "missing_buckets": missing_buckets,
                    "count_mismatches": count_mismatches,
                    "buckets": [{"label": b["label"], "cnt": b["cnt"]} for b in buckets],
                    "cross_table": cross_table,
                },
                ensure_ascii=False,
            ),
            1 if summary_complete else 0,
        ),
    )
    return report


def bucket_flag(conn: sqlite3.Connection) -> dict[str, Any]:
    """现行读口使用的「新桶旗」：只回报正式桶集合的齐套状态。"""
    report = reconcile_ship_buckets(conn)
    return {
        "flag": report["flag"],
        "chip": report["chip"],
        "complete": report["summary_complete"],
        "missing_buckets": report["missing_buckets"],
        "roster": report["roster"],
        "bone": BONE,
    }
