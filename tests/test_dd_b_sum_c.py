"""争用失败测 · bone drydock-bug-18-船态摘要漏桶。

两路同时改船态：
- 甲路：ship_registry.update_ship_status（船名册状态口）；
- 乙路：detention_box.place_in_vault（扣留匣同事务双写 vault + ships.dock_status + audit）。

并发冲刷后，摘要必须仍含「扣留复核」桶，且桶计数与 GROUP BY 账逐桶相等
（不漏桶、不双计错位）；影子联查判定为齐套。

另以子进程实跑并发双请求脚本 race_dd_b_sum.py --mode inproc，
要求脚本自检 RACE_OK 退出码 0。

红灯基线（修复前）：乙路把船置为 扣留复核，ship_summary 显式丢弃该桶，
逐桶对账断言失败。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

_TMP_DATA = tempfile.mkdtemp(prefix="dd-b-sum-c-")
os.environ["DRYDOCK_DATA"] = _TMP_DATA

DETENTION_LABEL = "扣留复核"
RACE_SCRIPT = ROOT / "race_dd_b_sum.py"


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


def _make_race_ships(db):
    from services.ship_registry import create_ship

    ship_a = create_ship(
        {
            "imo_code": "9183001",
            "ship_name": "竞舟一号",
            "ship_type": "散货船",
            "gross_tonnage": 30000.0,
            "flag_state": "中国",
            "dock_status": "在港待坞",
        },
        "race",
    )
    ship_b = create_ship(
        {
            "imo_code": "9183002",
            "ship_name": "竞舟二号",
            "ship_type": "油化船",
            "gross_tonnage": 28000.0,
            "flag_state": "中国",
            "dock_status": "在港待坞",
        },
        "race",
    )
    return int(ship_a["id"]), int(ship_b["id"])


def test_dual_path_concurrent_writes_keep_buckets_aligned(fresh_db):
    import db
    from services.detention_box import place_in_vault
    from services.ship_registry import ship_summary, update_ship_status

    sid_a, sid_b = _make_race_ships(fresh_db)
    errors: list[BaseException] = []

    def path_registry_status() -> None:
        """甲路：船名册状态口反复改船态（含切到扣留复核）。"""
        try:
            for i in range(24):
                status = DETENTION_LABEL if i % 2 == 0 else "在港待坞"
                update_ship_status(sid_a, status, "race-registry")
        except BaseException as exc:  # noqa: BLE001 - 汇集到主线程断言
            errors.append(exc)

    def path_detention_dual_write() -> None:
        """乙路：扣留匣同事务双写，每轮一条新扣留签并把船置扣留复核。"""
        try:
            for i in range(24):
                tag = f"VAULT-RACE-B-{sid_b}-{threading.get_ident()}-{i}"
                place_in_vault(
                    {
                        "ship_id": sid_b,
                        "vault_tag": tag,
                        "reason": "争用双写联查",
                        "held_items": "争用扣留物",
                    },
                    "race-vault",
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(path_registry_status),
            pool.submit(path_detention_dual_write),
        ]
        for fut in futures:
            fut.result()

    assert not errors, f"并发写路出现异常：{errors!r}"

    # 收尾：甲路船恢复在港待坞；乙路船保持扣留中（其 24 条匣均为扣留中）
    update_ship_status(sid_a, "在港待坞", "race-settle")

    summary = {str(r["label"]): int(r["cnt"]) for r in ship_summary()}
    with db.connect() as conn:
        raw_rows = conn.execute(
            "SELECT dock_status AS label, COUNT(*) AS n FROM ships "
            "GROUP BY dock_status"
        ).fetchall()
        raw = {str(r["label"]): int(r["n"]) for r in raw_rows}

    # 逐桶账实相等：漏桶（摘要缺标签）或双计错位（计数不等）都在此见红
    for label, n in raw.items():
        assert summary.get(label, 0) == n, (
            f"桶 {label} 错位：账={n} 摘要={summary.get(label, 0)}; summary={summary}"
        )
    assert sum(summary.values()) == sum(raw.values())
    assert DETENTION_LABEL in summary and summary[DETENTION_LABEL] >= 1

    from services.summary_reconcile import reconcile_ship_buckets

    with db.connect() as conn:
        recon = reconcile_ship_buckets(conn)
    assert recon["summary_complete"] is True
    assert recon["missing_buckets"] == []
    assert recon["aligned"] is True

    with db.connect() as conn:
        shadow_ok = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM drydock_edge_shadow "
                "WHERE kind = 'sum_joint_check' AND ok_flag = 1"
            ).fetchone()["n"]
        )
    assert shadow_ok >= 1


def test_same_ship_contention_does_not_dup_count(fresh_db):
    """同一条船被两路同时改态：最终仍只在一个桶里计一次。"""
    import db
    from services.detention_box import place_in_vault
    from services.ship_registry import ship_summary, update_ship_status

    sid_a, _sid_b = _make_race_ships(fresh_db)
    errors: list[BaseException] = []

    def via_status() -> None:
        try:
            for i in range(16):
                update_ship_status(
                    sid_a,
                    DETENTION_LABEL if i % 3 == 0 else "坞内检修",
                    "race-same-a",
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def via_vault() -> None:
        try:
            for i in range(16):
                place_in_vault(
                    {
                        "ship_id": sid_a,
                        "vault_tag": f"VAULT-SAME-{sid_a}-{threading.get_ident()}-{i}",
                        "reason": "同船争用",
                        "held_items": "x",
                    },
                    "race-same-b",
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(via_status), pool.submit(via_vault)]
        for fut in futures:
            fut.result()

    assert not errors, f"同船争用异常：{errors!r}"

    summary = {str(r["label"]): int(r["cnt"]) for r in ship_summary()}
    with db.connect() as conn:
        total = int(conn.execute("SELECT COUNT(*) AS n FROM ships").fetchone()["n"])
        det = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM ships WHERE dock_status = ?",
                (DETENTION_LABEL,),
            ).fetchone()["n"]
        )
    assert sum(summary.values()) == total
    assert summary.get(DETENTION_LABEL, 0) == det


@pytest.mark.skipif(not RACE_SCRIPT.exists(), reason="race_dd_b_sum.py 尚未落地")
def test_race_script_inproc_self_check(tmp_path):
    """race_dd_b_sum.py --mode inproc 必须自检通过（RACE_OK）。"""
    env = os.environ.copy()
    env["DRYDOCK_DATA"] = str(tmp_path / "race-inproc")
    proc = subprocess.run(
        [sys.executable, str(RACE_SCRIPT), "--mode", "inproc", "--rounds", "6"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, f"race 脚本失败：\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "RACE_OK" in proc.stdout
