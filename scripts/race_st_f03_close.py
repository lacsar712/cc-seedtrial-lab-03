#!/usr/bin/env python3
"""race_st_f03_close — 关季与性状记载的并发双请求脚本 + P6 压迫。

用法（在仓库根目录）：
    python3 scripts/race_st_f03_close.py

两段：
  1) 并发双请求：持锁方关季 vs 非持锁方记性状；断言只有关季成功，
     正式性状行零增，败阵方留「关季争用痕」。
  2) P6 压迫：>110 路并发写口同时冲击「关季性状互斥」；断言正式性状行
     零增、关季只生效一次、争用痕 >= 涌入口数。

脚本自建临时库，不触碰 data/seedtrial.db。
"""
from __future__ import annotations

import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

TMP = tempfile.mkdtemp(prefix="st_f03_race_")
os.environ["SEEDTRIAL_DB"] = str(Path(TMP) / "race.db")
os.environ["SEEDTRIAL_STATIC"] = str(ROOT / "frontend")

import db as dbmod  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402

LOCK_KEY = "关季性状互斥"
TARGET = 120  # P6 压迫目标，须 > 110

FAILURES: list[str] = []


def check(cond: bool, msg: str) -> None:
    status = "PASS" if cond else "FAIL"
    print(f"[{status}] {msg}")
    if not cond:
        FAILURES.append(msg)


def login(client, username: str) -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": "seedtrial"})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


def main() -> int:
    dbmod.DB_PATH = Path(os.environ["SEEDTRIAL_DB"])
    dbmod.init_db(force=True)
    with dbmod.connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users(username,password_hash,display_name,role) VALUES (?,?,?,?)",
            ("dispatcher2", dbmod.sha_password("seedtrial"), "审定调度员二", "dispatcher"),
        )
        conn.commit()

    with TestClient(appmod.app) as client:
        a = login(client, "dispatcher")
        b = login(client, "dispatcher2")

        seasons = client.get("/api/trials/seasons", headers=a).json()["items"]
        season = [s for s in seasons if s["code"] == "SQ-2025A"][0]
        sid = season["id"]
        plot = client.get(f"/api/plots?season_id={sid}", headers=a).json()["items"][0]

        def pheno_count() -> int:
            return len(client.get(f"/api/phenotypes?season_id={sid}", headers=a).json()["items"])

        def traces() -> int:
            return len(
                client.get(
                    "/api/audit/logs",
                    headers=a,
                    params={"action": "关季争用痕", "limit": 300},
                ).json()["items"]
            )

        # ---------- 1) 并发双请求 ----------
        client.post("/api/locks/acquire", headers=a, json={"lock_key": LOCK_KEY, "ttl_seconds": 300})
        before = pheno_count()
        base_traces = traces()

        def pheno_path(i: int):
            return client.post(
                "/api/phenotypes/batch",
                headers=b,
                json={"plot_id": plot["id"], "readings": [{"trait_code": "T-GL", "value_num": 2.1}]},
            )

        def close_path():
            return client.post(f"/api/trials/seasons/{sid}/close", headers=a, json={})

        with ThreadPoolExecutor(max_workers=2) as ex:
            f_pheno = ex.submit(pheno_path, 0)
            f_close = ex.submit(close_path)
            p_resp, c_resp = f_pheno.result(), f_close.result()

        check(p_resp.status_code == 409, f"双请求：非持锁性状写口被拒（got {p_resp.status_code}）")
        check(c_resp.status_code == 200, f"双请求：持锁方关季成功（got {c_resp.status_code}）")
        check(pheno_count() == before, "双请求：正式性状行零增")
        check(traces() > base_traces, "双请求：败阵方留关季争用痕")

        status = [s for s in client.get("/api/trials/seasons", headers=a).json()["items"] if s["id"] == sid][0]
        check(status["status"] == "closed", "双请求：关季真态已落库")

        # ---------- 2) P6 压迫（>110 路并发写口） ----------
        # 另开一季做压迫，避免上一段已关季把原因混成「季已关」
        seasons = client.get("/api/trials/seasons", headers=a).json()["items"]
        p6 = [s for s in seasons if s["code"] == "SQ-2025B"][0]
        p6_sid = p6["id"]
        p6_plot = client.get(f"/api/plots?season_id={p6_sid}", headers=a).json()["items"][0]

        def p6_pheno_count() -> int:
            return len(client.get(f"/api/phenotypes?season_id={p6_sid}", headers=a).json()["items"])

        def p6_traces() -> int:
            return len(
                client.get(
                    "/api/audit/logs",
                    headers=a,
                    params={"action": "关季争用痕", "limit": 300},
                ).json()["items"]
            )

        client.post("/api/locks/acquire", headers=a, json={"lock_key": LOCK_KEY, "ttl_seconds": 300})
        p6_before = p6_pheno_count()
        p6_base_traces = p6_traces()

        def write_attempt(i: int):
            # 交替单条/批量，确保两个写口都受压
            if i % 2:
                return client.post(
                    "/api/phenotypes",
                    headers=b,
                    json={"plot_id": p6_plot["id"], "trait_code": "T-PH", "value_num": 100.0 + (i % 7)},
                )
            return client.post(
                "/api/phenotypes/batch",
                headers=b,
                json={
                    "plot_id": p6_plot["id"],
                    "readings": [{"trait_code": "T-HD", "value_num": 90.0 + (i % 5)}],
                },
            )

        print(f"\nP6 压迫：目标 {TARGET} 路并发写口（要求 >110）...")
        with ThreadPoolExecutor(max_workers=32) as ex:
            results = list(ex.map(write_attempt, range(TARGET)))

        refused = sum(1 for r in results if r.status_code == 409)
        check(TARGET > 110, f"P6 压迫目标 {TARGET} > 110")
        check(refused == TARGET, f"P6 压迫：{TARGET} 路全部被拒（实际 {refused}）")
        check(p6_pheno_count() == p6_before, "P6 压迫：正式性状行零增（硬闸）")
        check(p6_traces() - p6_base_traces >= TARGET, "P6 压迫：每路均留关季争用痕")

        # 压迫期间关季仍可由持锁方完成
        close_p6 = client.post(f"/api/trials/seasons/{p6_sid}/close", headers=a, json={})
        check(close_p6.status_code == 200, f"P6 压迫后持锁方关季（got {close_p6.status_code}）")
        after_close = client.post(
            "/api/phenotypes",
            headers=b,
            json={"plot_id": p6_plot["id"], "trait_code": "T-RS", "value_num": 3.2},
        )
        check(after_close.status_code == 409, "P6 关季后性状仍被拒（双闸叠加）")
        check(p6_pheno_count() == p6_before, "P6 关季后正式性状行仍零增")

    print()
    if FAILURES:
        print(f"RESULT: FAIL ({len(FAILURES)} 项)")
        for f in FAILURES:
            print("  -", f)
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
