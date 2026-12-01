"""ST-F03 争用失败测：占位键「关季性状互斥」。

未持锁方仅记「关季争用痕」，正式性状位（phenotype_records）禁写。
两路抢锁，败阵方若占用正式栏，本文件须红。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

LOCK_KEY = "关季性状互斥"


def _second_dispatcher(client):
    """测试内注入第二名调度员，用于真实的双人持锁语义；不改现网账号口令。"""
    import db as dbmod

    with dbmod.connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users(username,password_hash,display_name,role) VALUES (?,?,?,?)",
            ("dispatcher2", dbmod.sha_password("seedtrial"), "审定调度员二", "dispatcher"),
        )
        conn.commit()
    r = client.post("/api/auth/login", json={"username": "dispatcher2", "password": "seedtrial"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _rice_season(client, auth):
    seasons = client.get("/api/trials/seasons", headers=auth).json()["items"]
    return [s for s in seasons if s["code"] == "SQ-2025A"][0]


def _first_plot(client, auth, season_id):
    plots = client.get(f"/api/plots?season_id={season_id}", headers=auth).json()["items"]
    assert plots
    return plots[0]


def _pheno_count(client, auth, season_id):
    return len(client.get(f"/api/phenotypes?season_id={season_id}", headers=auth).json()["items"])


def _acquire(client, auth, key=LOCK_KEY):
    r = client.post("/api/locks/acquire", headers=auth, json={"lock_key": key, "ttl_seconds": 300})
    assert r.status_code == 200, r.text


def _traces(client, auth):
    r = client.get(
        "/api/audit/logs",
        headers=auth,
        params={"action": "关季争用痕", "limit": 300},
    )
    assert r.status_code == 200, r.text
    return r.json()["items"]


def test_pheno_non_holder_is_refused_and_leaves_trace(client, auth):
    season = _rice_season(client, auth)
    plot = _first_plot(client, auth, season["id"])
    other = _second_dispatcher(client)
    _acquire(client, auth)  # dispatcher 持锁
    before = _pheno_count(client, auth, season["id"])

    r = client.post(
        "/api/phenotypes",
        headers=other,
        json={"plot_id": plot["id"], "trait_code": "T-PH", "value_num": 101.0},
    )

    assert r.status_code == 409, r.text
    assert _pheno_count(client, auth, season["id"]) == before
    traces = _traces(client, auth)
    assert any(t["target"] == LOCK_KEY for t in traces), traces


def test_batch_pheno_non_holder_is_refused_and_leaves_trace(client, auth):
    season = _rice_season(client, auth)
    plot = _first_plot(client, auth, season["id"])
    other = _second_dispatcher(client)
    _acquire(client, auth)
    before = _pheno_count(client, auth, season["id"])

    r = client.post(
        "/api/phenotypes/batch",
        headers=other,
        json={
            "plot_id": plot["id"],
            "readings": [{"trait_code": "T-HD", "value_num": 94.0}],
        },
    )

    assert r.status_code == 409, r.text
    assert _pheno_count(client, auth, season["id"]) == before
    assert any(t["target"] == LOCK_KEY for t in _traces(client, auth))


def test_close_non_holder_is_refused_and_leaves_trace(client, auth):
    season = _rice_season(client, auth)
    other = _second_dispatcher(client)
    _acquire(client, auth)

    r = client.post(f"/api/trials/seasons/{season['id']}/close", headers=other, json={})

    assert r.status_code == 409, r.text
    seasons = client.get("/api/trials/seasons", headers=auth).json()["items"]
    still = [s for s in seasons if s["id"] == season["id"]][0]
    assert still["status"] == "open"
    assert any(t["target"] == LOCK_KEY for t in _traces(client, auth))


def test_two_paths_race_one_loses_without_formal_write(client, auth):
    """持锁方关季、非持锁方抢记性状：败阵方只留痕，正式性状位零增。"""
    season = _rice_season(client, auth)
    plot = _first_plot(client, auth, season["id"])
    other = _second_dispatcher(client)
    _acquire(client, auth)
    before = _pheno_count(client, auth, season["id"])

    def pheno_path():
        return client.post(
            "/api/phenotypes/batch",
            headers=other,
            json={
                "plot_id": plot["id"],
                "readings": [{"trait_code": "T-GL", "value_num": 2.2}],
            },
        )

    def close_path():
        return client.post(f"/api/trials/seasons/{season['id']}/close", headers=auth, json={})

    with ThreadPoolExecutor(max_workers=2) as ex:
        pheno_resp, close_resp = [f.result() for f in (ex.submit(pheno_path), ex.submit(close_path))]

    assert pheno_resp.status_code == 409, pheno_resp.text
    assert close_resp.status_code == 200, close_resp.text
    assert _pheno_count(client, auth, season["id"]) == before
    assert any(t["target"] == LOCK_KEY for t in _traces(client, auth))
