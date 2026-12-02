#!/usr/bin/env python3
"""race_dd_b_sum · 船态摘要漏桶争用双请求脚本。

骨签：drydock-bug-18-船态摘要漏桶

两路同时改船态：
  甲路 POST /api/ships/{id}/status  → ship_registry.update_ship_status
  乙路 POST /api/vault              → detention_box.place_in_vault
                                      （同事务双写 detention_vault + ships.dock_status + audit_log）

冲刷后做账实联查：
  - /api/dashboard 的 ship_status_breakdown 必须含「扣留复核」桶且计数正确；
  - reconcile.summary_complete=True、missing_buckets=[]；
  - 摘要桶计数之和 == ships 总数；扣留桶计数 == ships 中扣留复核数；
  - /api/ships?status=扣留复核 明细口能看见乙路船。

模式：
  http   对运行中的服务并发打双请求（默认 http://127.0.0.1:12957）；
  inproc 同进程线程并发调用两路 service（子进程/无服务环境自检用）。

退出码：0 = RACE_OK；1 = 联查失败；2 = 环境/连接错误。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
DETENTION_LABEL = "扣留复核"
LOGIN_USER = os.environ.get("DRYDOCK_RACE_USER", "dispatcher")
LOGIN_PASS = os.environ.get("DRYDOCK_RACE_PASS", "drydock")


def _report(checks: list[tuple[str, bool, str]]) -> int:
    ok_all = True
    for name, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name} :: {detail}")
        ok_all = ok_all and ok
    if ok_all:
        print("RACE_OK bone=drydock-bug-18-船态摘要漏桶 checks=%d" % len(checks))
        return 0
    print("RACE_FAIL bone=drydock-bug-18-船态摘要漏桶 checks=%d" % len(checks))
    return 1


# ---------------------------------------------------------------------------
# http 模式
# ---------------------------------------------------------------------------

class HttpRaceClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.session_cookie = ""
        self._login()

    def _login(self) -> None:
        jar = CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        form = urllib.parse.urlencode(
            {"username": LOGIN_USER, "password": LOGIN_PASS}
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/login",
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with opener.open(req, timeout=15) as resp:
            resp.read()
        for cookie in jar:
            if cookie.name == "session":
                self.session_cookie = f"{cookie.name}={cookie.value}"
        if not self.session_cookie:
            raise RuntimeError("登录后未取得 session cookie")

    def request(self, method: str, path: str, body: dict | None = None,
                timeout: int = 30) -> tuple[int, dict]:
        url = f"{self.base_url}{path}"
        data = None
        headers = {"Accept": "application/json"}
        if self.session_cookie:
            headers["Cookie"] = self.session_cookie
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = {"error": raw[:200]}
            return exc.code, payload


def run_http(base_url: str, rounds: int) -> int:
    ts = int(time.time())
    client = HttpRaceClient(base_url)

    # 准备两条争用船
    _, ship_a = client.request("POST", "/api/ships", {
        "imo_code": f"919{ts % 1000000:06d}1",
        "ship_name": f"竞舟甲RACE{ts}",
        "ship_type": "散货船",
        "gross_tonnage": 31000.0,
        "flag_state": "中国",
        "dock_status": "在港待坞",
    })
    _, ship_b = client.request("POST", "/api/ships", {
        "imo_code": f"919{ts % 1000000:06d}2",
        "ship_name": f"竞舟乙RACE{ts}",
        "ship_type": "油化船",
        "gross_tonnage": 27000.0,
        "flag_state": "中国",
        "dock_status": "在港待坞",
    })
    sid_a = int(ship_a["item"]["id"])
    sid_b = int(ship_b["item"]["id"])
    name_b = ship_b["item"]["ship_name"]

    write_errors: list[str] = []
    lock = threading.Lock()

    def path_status() -> None:
        for i in range(rounds):
            status = DETENTION_LABEL if i % 2 == 0 else "在港待坞"
            code, payload = client.request(
                "POST", f"/api/ships/{sid_a}/status", {"dock_status": status}
            )
            if code != 200 or not payload.get("ok"):
                with lock:
                    write_errors.append(f"status#{i} code={code} payload={payload}")

    def path_vault() -> None:
        for i in range(rounds):
            tag = f"RACE18-{ts}-B-{threading.get_ident()}-{i}"
            code, payload = client.request("POST", "/api/vault", {
                "ship_id": sid_b,
                "vault_tag": tag,
                "reason": "race_dd_b_sum 争用双写",
                "held_items": "争用扣留物",
            })
            if code != 201 or not payload.get("ok"):
                with lock:
                    write_errors.append(f"vault#{i} code={code} payload={payload}")

    started = time.time()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(path_status), pool.submit(path_vault)]
        for fut in futs:
            fut.result()
    # 收尾：甲路恢复在港待坞；乙路保持扣留复核（其每轮匣均为扣留中）
    client.request("POST", f"/api/ships/{sid_a}/status",
                   {"dock_status": "在港待坞"})
    print(f"burst done in {time.time() - started:.1f}s, rounds/worker={rounds}")

    code, dash = client.request("GET", "/api/dashboard")
    checks: list[tuple[str, bool, str]] = []
    checks.append(("双路写请求全部成功", not write_errors,
                   f"errors={len(write_errors)}" + (f" first={write_errors[0]}" if write_errors else "")))
    checks.append(("dashboard HTTP 200", code == 200, f"code={code}"))
    if code != 200:
        return _report(checks)

    buckets = {str(b["label"]): int(b["cnt"]) for b in dash.get("ship_status_breakdown", [])}
    recon = dash.get("reconcile") or {}
    cross = recon.get("cross_table") or {}

    checks.append((
        "摘要含扣留复核桶且计数>=1",
        buckets.get(DETENTION_LABEL, 0) >= 1,
        f"buckets={buckets}",
    ))
    checks.append((
        "对账 summary_complete 且无漏桶",
        recon.get("summary_complete") is True and recon.get("missing_buckets") == [],
        f"flag={recon.get('flag')} missing={recon.get('missing_buckets')} chip={recon.get('chip')}",
    ))
    checks.append((
        "摘要桶计数之和 == 船名册总数",
        sum(buckets.values()) == int(cross.get("ships_total", -1)),
        f"summary_sum={sum(buckets.values())} ships_total={cross.get('ships_total')}",
    ))
    checks.append((
        "扣留桶计数 == ships 扣留复核数",
        buckets.get(DETENTION_LABEL) == int(cross.get("detention_status_ships", -2)),
        f"bucket={buckets.get(DETENTION_LABEL)} detail={cross.get('detention_status_ships')}",
    ))

    code2, ships_payload = client.request(
        "GET", "/api/ships?" + urllib.parse.urlencode({"status": DETENTION_LABEL})
    )
    detail_names = {s.get("ship_name") for s in ships_payload.get("items", [])}
    checks.append((
        "明细口 /api/ships?status=扣留复核 可见乙路船",
        code2 == 200 and name_b in detail_names,
        f"code={code2} name_b={name_b} detail_names={sorted(n for n in detail_names if n)}",
    ))
    checks.append((
        "页灯与对账同骨",
        dash.get("summary_lamp") == recon.get("chip"),
        f"lamp={dash.get('summary_lamp')} chip={recon.get('chip')}",
    ))
    return _report(checks)


# ---------------------------------------------------------------------------
# inproc 模式
# ---------------------------------------------------------------------------

def run_inproc(data_dir: str, rounds: int) -> int:
    data_path = Path(data_dir)
    data_path.mkdir(parents=True, exist_ok=True)
    os.environ["DRYDOCK_DATA"] = str(data_path)
    sys.path.insert(0, str(BACKEND))

    import db  # noqa: E402
    import seed  # noqa: E402
    from services.detention_box import place_in_vault  # noqa: E402
    from services.ship_registry import (  # noqa: E402
        create_ship,
        ship_summary,
        update_ship_status,
    )
    from services.summary_reconcile import reconcile_ship_buckets  # noqa: E402

    db.DATA_DIR = data_path
    db.DB_PATH = data_path / "drydock.sqlite3"
    db.DB_PATH.unlink(missing_ok=True)
    db.init_schema()
    seed.seed_data()

    ts = int(time.time())
    ship_a = create_ship({
        "imo_code": f"918{ts % 1000000:06d}1", "ship_name": f"竞舟甲INPROC{ts}",
        "ship_type": "散货船", "gross_tonnage": 31000.0, "flag_state": "中国",
        "dock_status": "在港待坞",
    }, "race")
    ship_b = create_ship({
        "imo_code": f"918{ts % 1000000:06d}2", "ship_name": f"竞舟乙INPROC{ts}",
        "ship_type": "油化船", "gross_tonnage": 27000.0, "flag_state": "中国",
        "dock_status": "在港待坞",
    }, "race")
    sid_a, sid_b = int(ship_a["id"]), int(ship_b["id"])

    errors: list[BaseException] = []

    def path_status() -> None:
        try:
            for i in range(rounds):
                update_ship_status(
                    sid_a, DETENTION_LABEL if i % 2 == 0 else "在港待坞", "race-status"
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def path_vault() -> None:
        try:
            for i in range(rounds):
                place_in_vault({
                    "ship_id": sid_b,
                    "vault_tag": f"RACE18-INPROC-{ts}-{threading.get_ident()}-{i}",
                    "reason": "race_dd_b_sum inproc 争用双写",
                    "held_items": "争用扣留物",
                }, "race-vault")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(path_status), pool.submit(path_vault)]
        for fut in futs:
            fut.result()
    update_ship_status(sid_a, "在港待坞", "race-settle")

    buckets = {str(r["label"]): int(r["cnt"]) for r in ship_summary()}
    with db.connect() as conn:
        raw = {
            str(r["label"]): int(r["n"])
            for r in conn.execute(
                "SELECT dock_status AS label, COUNT(*) AS n FROM ships GROUP BY dock_status"
            ).fetchall()
        }
        recon = reconcile_ship_buckets(conn)
        shadow_ok = int(conn.execute(
            "SELECT COUNT(*) AS n FROM drydock_edge_shadow "
            "WHERE kind='sum_joint_check' AND ok_flag=1"
        ).fetchone()["n"])

    checks: list[tuple[str, bool, str]] = [
        ("并发双路无异常", not errors, f"errors={errors!r}"),
        ("摘要含扣留复核桶且>=1", buckets.get(DETENTION_LABEL, 0) >= 1, f"buckets={buckets}"),
        ("逐桶账实相等（无漏桶/双计）",
         all(buckets.get(label, 0) == n for label, n in raw.items())
         and sum(buckets.values()) == sum(raw.values()),
         f"raw={raw} summary={buckets}"),
        ("正规联查齐套", recon["summary_complete"] and recon["missing_buckets"] == [],
         f"flag={recon['flag']} chip={recon['chip']}"),
        ("影子对账落痕 ok_flag=1", shadow_ok >= 1, f"shadow_ok_rows={shadow_ok}"),
    ]
    return _report(checks)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="race_dd_b_sum 船态摘要漏桶争用自检")
    parser.add_argument("--mode", choices=["http", "inproc"], default="http")
    parser.add_argument("--base-url", default=os.environ.get(
        "RACE_BASE_URL", "http://127.0.0.1:12957"))
    parser.add_argument("--rounds", type=int, default=12)
    parser.add_argument("--data-dir", default=tempfile.mkdtemp(prefix="race-dd-b-sum-"))
    args = parser.parse_args(argv)

    try:
        if args.mode == "http":
            return run_http(args.base_url, args.rounds)
        return run_inproc(args.data_dir, args.rounds)
    except (urllib.error.URLError, OSError, RuntimeError) as exc:
        print(f"RACE_FAIL 环境/连接错误：{type(exc).__name__}: {exc}")
        print("提示：http 模式需先启动服务，例如 "
              "DRYDOCK_DATA=/tmp/dd-live python -m uvicorn main:app "
              "--app-dir backend --host 127.0.0.1 --port 12957")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
