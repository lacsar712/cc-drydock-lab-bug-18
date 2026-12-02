"""失败测甲 · bone drydock-bug-18-船态摘要漏桶。

夹具：胶州湾已标「扣留复核」（经扣留匣同事务双写落库），
明细口（船名册过滤 / 扣留匣）看得见，船态摘要口必须有「扣留复核」桶计数。

红灯基线（修复前）：
- tests/test_dd_b_sum_a.py::test_summary_contains_detention_bucket 断言失败
  （ship_summary 把 扣留复核 行 GROUP BY 出来后又被显式丢弃）。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

_TMP_DATA = tempfile.mkdtemp(prefix="dd-b-sum-a-")
os.environ["DRYDOCK_DATA"] = _TMP_DATA

JZW_IMO = "9181818"
JZW_NAME = "胶州湾"
JZW_TAG = "VAULT-JZW-18"
DETENTION_LABEL = "扣留复核"


@pytest.fixture()
def fresh_db():
    """每个用例一套全新坞检库（指向本文件专属临时目录）并播种。"""
    import db
    import seed

    data_dir = Path(_TMP_DATA)
    db.DATA_DIR = data_dir
    db.DB_PATH = data_dir / "drydock.sqlite3"
    db.DB_PATH.unlink(missing_ok=True)
    db.init_schema()
    seed.seed_data()
    return db


def hang_jiaozhouwan_detention(db) -> dict:
    """挂夹具：胶州湾 → 进船名册 → 入扣留匣（同事务双写船态=扣留复核）。"""
    from services.detention_box import place_in_vault
    from services.ship_registry import create_ship

    ship = create_ship(
        {
            "imo_code": JZW_IMO,
            "ship_name": JZW_NAME,
            "ship_type": "散货船",
            "gross_tonnage": 41200.0,
            "flag_state": "中国",
            "dock_status": "在港待坞",
        },
        "dispatcher",
    )
    vault = place_in_vault(
        {
            "ship_id": int(ship["id"]),
            "vault_tag": JZW_TAG,
            "reason": "胶州湾船级重点项目复核",
            "held_items": "旧适航证正本;坞检报告草稿",
        },
        "dispatcher",
    )
    return {"ship": ship, "vault": vault}


@pytest.fixture()
def client(fresh_db):
    pytest.importorskip("httpx")  # starlette TestClient 依赖；缺失时仅跳过 HTTP 用例
    from starlette.testclient import TestClient

    import main  # noqa: F401  （导入即播种；路由全部走 db 模块动态路径）

    return TestClient(main.app)


def test_fixture_detention_ship_visible_in_detail_surfaces(fresh_db):
    """夹具自检：明细红侧（船名册过滤 + 扣留匣）必须看得见胶州湾。"""
    hang_jiaozhouwan_detention(fresh_db)
    from services.detention_box import list_vault_items
    from services.ship_registry import list_ships

    detained = list_ships(status=DETENTION_LABEL)
    assert JZW_NAME in {s["ship_name"] for s in detained}

    vault_rows = list_vault_items()
    hit = [
        v
        for v in vault_rows
        if v.get("vault_tag") == JZW_TAG and v.get("ship_name") == JZW_NAME
    ]
    assert len(hit) == 1
    assert hit[0]["status"] == "扣留中"


def test_summary_contains_detention_bucket(fresh_db):
    """失败测甲核心：摘要聚合必须含「扣留复核」桶且计数与账一致。"""
    hang_jiaozhouwan_detention(fresh_db)
    from services.ship_registry import ship_summary

    rows = ship_summary()
    buckets = {str(r["label"]): int(r["cnt"]) for r in rows}

    assert DETENTION_LABEL in buckets, f"摘要漏桶：实际桶={sorted(buckets)}"
    assert buckets[DETENTION_LABEL] >= 1

    with fresh_db.connect() as conn:
        truth = conn.execute(
            "SELECT COUNT(*) AS n FROM ships WHERE dock_status = ?",
            (DETENTION_LABEL,),
        ).fetchone()["n"]
    assert buckets[DETENTION_LABEL] == int(truth)


def test_dashboard_api_breakdown_and_ships_list_agree(fresh_db, client):
    """HTTP 账实联查：/api/dashboard 摘要条与 /api/ships?status= 明细同骨。"""
    hang_jiaozhouwan_detention(fresh_db)

    resp = client.get("/api/dashboard")
    assert resp.status_code == 200
    data = resp.json()
    breakdown = data.get("ship_status_breakdown") or []
    buckets = {str(b["label"]): int(b["cnt"]) for b in breakdown}

    assert DETENTION_LABEL in buckets, f"dashboard 摘要漏桶：{sorted(buckets)}"
    assert buckets[DETENTION_LABEL] >= 1

    ships_resp = client.get(
        "/api/ships?status=" + quote(DETENTION_LABEL, safe="")
    )
    assert ships_resp.status_code == 200
    detail_names = {s["ship_name"] for s in ships_resp.json()["items"]}
    assert JZW_NAME in detail_names

    with fresh_db.connect() as conn:
        total_ships = int(
            conn.execute("SELECT COUNT(*) AS n FROM ships").fetchone()["n"]
        )
    assert sum(buckets.values()) == total_ships, "摘要桶计数之和与船名册总数错位"
