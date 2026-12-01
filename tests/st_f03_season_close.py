"""ST-F03 甲路径失败测：试验季已关仍记性状（正式性状行）。

复现夹具「试验季已关仍记性状」：
  关季后任何性状写口（单条 / 批量）都不得让 phenotype_records 正式行增加。
本文件对应取舍册甲路径——开季校验与正式性状行同事务；关季则事务失败、零增行。
"""
from __future__ import annotations


def _rice_season(client, auth):
    seasons = client.get("/api/trials/seasons", headers=auth).json()["items"]
    return [s for s in seasons if s["code"] == "SQ-2025A"][0]


def _first_plot(client, auth, season_id):
    plots = client.get(f"/api/plots?season_id={season_id}", headers=auth).json()["items"]
    assert plots, "种子数据应含小区"
    return plots[0]


def _pheno_count(client, auth, season_id):
    rows = client.get(f"/api/phenotypes?season_id={season_id}", headers=auth).json()["items"]
    return len(rows)


def _close(client, auth, season_id):
    r = client.post(f"/api/trials/seasons/{season_id}/close", headers=auth, json={})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "closed"


def test_single_pheno_after_close_is_rejected_and_zero_rows(client, auth):
    season = _rice_season(client, auth)
    plot = _first_plot(client, auth, season["id"])
    _close(client, auth, season["id"])
    before = _pheno_count(client, auth, season["id"])

    r = client.post(
        "/api/phenotypes",
        headers=auth,
        json={"plot_id": plot["id"], "trait_code": "T-PH", "value_num": 101.0},
    )

    assert r.status_code == 409, r.text
    assert _pheno_count(client, auth, season["id"]) == before


def test_batch_pheno_after_close_is_rejected_and_zero_rows(client, auth):
    """批量写口是当前漏点：关季后仍能 INSERT 正式性状行。"""
    season = _rice_season(client, auth)
    plot = _first_plot(client, auth, season["id"])
    _close(client, auth, season["id"])
    before = _pheno_count(client, auth, season["id"])

    r = client.post(
        "/api/phenotypes/batch",
        headers=auth,
        json={
            "plot_id": plot["id"],
            "readings": [
                {"trait_code": "T-PH", "value_num": 102.0},
                {"trait_code": "T-HD", "value_num": 93.0},
            ],
        },
    )

    assert r.status_code == 409, r.text
    assert _pheno_count(client, auth, season["id"]) == before


def test_season_board_pheno_rows_do_not_grow_after_close(client, auth):
    """关季真态与性状册同源对读：看板计数不得因关季写口漏写而增长。"""
    season = _rice_season(client, auth)
    plot = _first_plot(client, auth, season["id"])
    _close(client, auth, season["id"])

    before = client.get(f"/api/dashboard/season/{season['id']}", headers=auth).json()["phenotype_rows"]

    client.post(
        "/api/phenotypes",
        headers=auth,
        json={"plot_id": plot["id"], "trait_code": "T-YL", "value_num": 530.0},
    )
    client.post(
        "/api/phenotypes/batch",
        headers=auth,
        json={
            "plot_id": plot["id"],
            "readings": [{"trait_code": "T-RS", "value_num": 3.5}],
        },
    )

    after = client.get(f"/api/dashboard/season/{season['id']}", headers=auth).json()["phenotype_rows"]
    assert after == before
