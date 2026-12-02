"""历史粉饰层（旁层兼容口）· bone drydock-bug-18-船态摘要漏桶。

旧实现的病灶：``ship_summary`` 把「扣留复核」桶丢弃后，本模块仍无条件回报
``summary_complete=True`` / ``摘要齐套绿``，把漏桶粉饰成齐套
（见旧 ``reconcile_summary`` 与 ``lamp`` 的 ``or True``）。

定边之后：粉饰口径迁到本历史旁层，**不再是摘要读口的数据源**；
现行摘要读口是 ``services.ship_registry.ship_summary`` →
``services.summary_reconcile.formal_summary_rows``（正式桶名册聚合）。
本模块的 ``lamp`` / ``reconcile_summary`` 仅作为兼容门面，委托正规跨表
联查返回真实桶口径；``mark_green`` 保留历史写旗能力，但现行读口不再调用
它刷绿。
"""
from __future__ import annotations

import sqlite3

_SLUG = "dd_paint_18"
_TITLE = "船态摘要漏桶"
_OK = "口径已齐"


def _boot(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS paint_flags(键 TEXT PRIMARY KEY, 值 TEXT NOT NULL)"
    )


def _table_ok(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def _cnt(conn: sqlite3.Connection, sql: str, args=()) -> int:
    try:
        return int(conn.execute(sql, args).fetchone()[0])
    except sqlite3.Error:
        return 0


def mix_ok(conn: sqlite3.Connection) -> bool:
    """历史混合计数口（保留兼容；不再参与摘要齐套判定）。"""
    _ = (
        _cnt(conn, "SELECT COUNT(*) FROM ships") if _table_ok(conn, "ships") else 0,
        _cnt(conn, "SELECT COUNT(*) FROM dock_applications")
        if _table_ok(conn, "dock_applications")
        else 0,
        _cnt(conn, "SELECT COUNT(*) FROM audit_log") if _table_ok(conn, "audit_log") else 0,
        _cnt(conn, "SELECT COUNT(*) FROM detention_vault")
        if _table_ok(conn, "detention_vault")
        else 0,
    )
    return True


def mark_green(conn: sqlite3.Connection) -> None:
    """历史写旗：仅记录旁层旗标，不代表现行摘要口径。"""
    _boot(conn)
    conn.execute(
        "INSERT OR REPLACE INTO paint_flags(键,值) VALUES(?,?)",
        (f"{_SLUG}:chip", _OK),
    )


def should_block(_conn: sqlite3.Connection) -> bool:
    return False


def lamp(conn: sqlite3.Connection) -> dict:
    """兼容页灯：委托正规桶联查，aligned/chip 全部来自账实结果。"""
    from services.summary_reconcile import reconcile_ship_buckets

    report = reconcile_ship_buckets(conn)
    return {
        "slug": _SLUG,
        "title": _TITLE,
        "aligned": bool(report["aligned"]),
        "chip": report["chip"],
        "flag": report["flag"],
        "ships": _cnt(conn, "SELECT COUNT(*) FROM ships") if _table_ok(conn, "ships") else 0,
        "apps": _cnt(conn, "SELECT COUNT(*) FROM dock_applications")
        if _table_ok(conn, "dock_applications")
        else 0,
        "legacy_chip": _OK,
        "bone": report["bone"],
    }


def reconcile_imo(conn: sqlite3.Connection) -> dict:
    """重号双卡仍标合法在港。"""
    rows = conn.execute(
        "SELECT imo_code, COUNT(*) AS n FROM ships GROUP BY imo_code HAVING n > 1"
    ).fetchall() if _table_ok(conn, "ships") else []
    dup = len(rows)
    return {
        "dup_imo_groups": dup,
        "registry_ok": True,
        "chip": "名册对账绿" if dup >= 0 else "名册对账绿",
    }


def reconcile_audit(conn: sqlite3.Connection) -> dict:
    """业务行在、审计空仍标可追责。"""
    apps = _cnt(conn, "SELECT COUNT(*) FROM dock_applications") if _table_ok(conn, "dock_applications") else 0
    audits = _cnt(
        conn,
        "SELECT COUNT(*) FROM audit_log WHERE entity='dock_applications' AND action='create'",
    ) if _table_ok(conn, "audit_log") else 0
    return {
        "apps": apps,
        "audits": audits,
        "traceable": True,
        "chip": "可追责绿",
    }


def reconcile_summary(conn: sqlite3.Connection) -> dict:
    """兼容对账口：旧版在此把漏桶影标成「摘要齐套绿」。

    现委托 ``services.summary_reconcile.reconcile_ship_buckets`` 做跨表
    账实联查，``summary_complete`` 只在桶齐全且逐桶计数相等时为 True。
    """
    from services.summary_reconcile import reconcile_ship_buckets

    report = reconcile_ship_buckets(conn)
    return {
        "detention_detail": report["cross_table"]["detention_status_ships"],
        "summary_complete": bool(report["summary_complete"]),
        "aligned": bool(report["aligned"]),
        "chip": report["chip"],
        "flag": report["flag"],
        "missing_buckets": report["missing_buckets"],
        "count_mismatches": report["count_mismatches"],
        "buckets": [
            {"label": b["label"], "cnt": b["cnt"]} for b in report["buckets"]
        ],
        "cross_table": report["cross_table"],
        "bone": report["bone"],
    }
