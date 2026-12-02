"""失败测乙 · bone drydock-bug-18-船态摘要漏桶。

对账不得把「漏桶影」标成摘要齐套绿：
- /api/dashboard 的 reconcile 必须是跨表联查（ships 摘要 ↔ 扣留匣 ↔ 桶名册），
  带 buckets / cross_table / missing_buckets 等证据，而不是 paint_18 的硬编码绿；
- paint_18.reconcile_summary 作为历史旁层兼容口，也必须回报真实口径；
- 工程形态 A：完整状态桶名册物化进正式桶表，残缺回刷必须被拒（拒回刷），
  被拒后正式桶集合仍含「扣留复核」。

红灯基线（修复前）：
- dashboard reconcile 只有 detention_detail/summary_complete/chip 三个粉饰键，
  断言 recon["buckets"] / recon["cross_table"] 直接失败；
- paint_18.reconcile_summary 无 missing_buckets/buckets；
- services.summary_reconcile 尚不存在，名册守卫用例报错（见红）。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

_TMP_DATA = tempfile.mkdtemp(prefix="dd-b-sum-b-")
os.environ["DRYDOCK_DATA"] = _TMP_DATA

DETENTION_LABEL = "扣留复核"


@pytest.fixture()
def fresh_db():
    import db
    import seed

    data_dir = Path(_TMP_DATA)
    db.DATA_DIR = data_dir
    db.DB_PATH = data_dir / "drydock.sqlite3"
    db.DB_PATH.unlink(missing_ok=True)
    db.init_schema()
    seed.seed_data()
    return db


def hang_jiaozhouwan_detention(db) -> None:
    from services.detention_box import place_in_vault
    from services.ship_registry import create_ship

    ship = create_ship(
        {
            "imo_code": "9182818",
            "ship_name": "胶州湾",
            "ship_type": "散货船",
            "gross_tonnage": 41200.0,
            "flag_state": "中国",
            "dock_status": "在港待坞",
        },
        "dispatcher",
    )
    place_in_vault(
        {
            "ship_id": int(ship["id"]),
            "vault_tag": "VAULT-JZW-B-18",
            "reason": "胶州湾船级重点项目复核",
            "held_items": "旧适航证正本",
        },
        "dispatcher",
    )


@pytest.fixture()
def client(fresh_db):
    pytest.importorskip("httpx")  # starlette TestClient 依赖；缺失时仅跳过 HTTP 用例
    from starlette.testclient import TestClient

    import main

    return TestClient(main.app)


def test_dashboard_reconcile_is_cross_table_and_honest(fresh_db, client):
    """乙核心：对账结果必须携带桶级与跨表证据，且绿得有依据。"""
    hang_jiaozhouwan_detention(fresh_db)

    data = client.get("/api/dashboard").json()
    recon = data.get("reconcile") or {}

    # 不再允许只有粉饰三键的假对账
    assert "buckets" in recon, "对账缺少正式桶集合 buckets"
    assert "cross_table" in recon, "对账缺少跨表联查 cross_table"
    assert "missing_buckets" in recon

    bucket_map = {str(b["label"]): int(b["cnt"]) for b in recon["buckets"]}
    assert DETENTION_LABEL in bucket_map
    assert bucket_map[DETENTION_LABEL] >= 1

    assert recon["missing_buckets"] == []
    assert recon["summary_complete"] is True
    assert recon["aligned"] is True
    assert recon.get("flag") in {"bucket_complete", "complete", "aligned"}

    cross = recon["cross_table"]
    # 种子里恒岳粮运已是扣留复核 + 一条扣留中匣；胶州湾是第二路夹具
    assert int(cross["detention_status_ships"]) >= 2
    assert int(cross["vault_open"]) >= 2
    assert int(cross["ships_total"]) == int(cross["summary_total"])

    # 页灯与对账同骨：summary_lamp 必须取自对账结论，而非路由里的硬编码常数
    assert data.get("summary_lamp") == recon["chip"]
    assert "摘要齐套绿" not in str(recon["chip"]) or recon["summary_complete"]


def test_paint_side_layer_reconcile_reports_truth(fresh_db):
    """历史旁层 paint_18 的对账口不得继续无条件 summary_complete=True。"""
    hang_jiaozhouwan_detention(fresh_db)
    import db
    import paint_18

    with db.connect() as conn:
        rec = paint_18.reconcile_summary(conn)

    assert rec["summary_complete"] is True
    assert rec.get("missing_buckets") == []
    assert any(
        str(b.get("label")) == DETENTION_LABEL and int(b.get("cnt", 0)) >= 1
        for b in rec.get("buckets", [])
    )


def test_roster_materialized_with_full_canonical_set(fresh_db):
    """形态 A：完整状态桶名册物化进正式桶表，五个法定桶一个不少。"""
    from services import summary_reconcile as summary_mod
    import db

    with db.connect() as conn:
        roster = summary_mod.materialize_roster(conn)
    labels = {str(r["label"]) for r in roster}
    assert set(summary_mod.CANONICAL_DOCK_STATUSES) <= labels
    assert DETENTION_LABEL in labels


def test_roster_refresh_rejects_incomplete_rollback(fresh_db):
    """拒回刷：用残缺桶集合刷新名册必须被拒，且正式集合不被回刷掉。"""
    from services import summary_reconcile as summary_mod
    import db

    with db.connect() as conn:
        summary_mod.materialize_roster(conn)
        with pytest.raises(summary_mod.RosterRefreshRejected):
            summary_mod.refresh_roster_with_guard(
                conn, ["在港待坞", "坞内检修"]  # 故意漏掉 扣留复核 等
            )
        roster = summary_mod.materialize_roster(conn)
    assert DETENTION_LABEL in {str(r["label"]) for r in roster}
    assert "已出坞" in {str(r["label"]) for r in roster}


def test_shadow_joint_check_records_verdict(fresh_db, client):
    """同事务双写联查影子对账：影子旁层必须留下 sum_joint_check 判定行。"""
    hang_jiaozhouwan_detention(fresh_db)
    client.get("/api/dashboard")  # 触发联查 + 影子落痕

    import db

    with db.connect() as conn:
        rows = conn.execute(
            "SELECT kind, ok_flag, payload FROM drydock_edge_shadow "
            "WHERE kind = 'sum_joint_check' ORDER BY id DESC LIMIT 3"
        ).fetchall()
    assert rows, "影子对账表缺少 sum_joint_check 记录"
    latest = rows[0]
    assert int(latest["ok_flag"]) == 1
    assert DETENTION_LABEL in str(latest["payload"])
