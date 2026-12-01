"""ST-F03 乙路径失败测：性状记载页不得把关季误开放映成「可记」假绿。

假绿分属不同服务：
  - 后端工作流/看板把「已关季但有封存 DUS」推断成 dus_sealed，仍报 add_pheno=True；
  - 前端性状记载页不看季状态，照常渲染保存按钮。
本文件分别盯住这两处，不允许单点救齐。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _rice_season(client, auth):
    seasons = client.get("/api/trials/seasons", headers=auth).json()["items"]
    return [s for s in seasons if s["code"] == "SQ-2025A"][0]


def _rice_variety(client, auth):
    vars_ = client.get("/api/trials/varieties", headers=auth).json()["items"]
    return [v for v in vars_ if v["code"] == "VN-RY-01"][0]


def test_pipeline_blocks_pheno_on_closed_season_even_with_sealed_dus(client, auth):
    """已关季 + 已封存 DUS 时，看板仍不得把性状写口映射成开放（假绿）。"""
    season = _rice_season(client, auth)
    variety = _rice_variety(client, auth)

    up = client.post(
        "/api/dus/reviews",
        headers=auth,
        json={
            "season_id": season["id"],
            "variety_id": variety["id"],
            "specificity": 0.9,
            "uniformity": 0.88,
            "stability": 0.82,
        },
    )
    assert up.status_code == 200, up.text
    seal = client.post(f"/api/dus/{up.json()['id']}/seal", headers=auth)
    assert seal.status_code == 200, seal.text

    close = client.post(f"/api/trials/seasons/{season['id']}/close", headers=auth, json={})
    assert close.status_code == 200, close.text

    board = client.get(f"/api/dashboard/season/{season['id']}", headers=auth).json()
    assert board["pipeline"]["flags"]["season_open"] is False
    assert board["pipeline"]["writes"]["add_pheno"] is False


def test_pheno_view_disables_write_when_season_closed():
    """性状记载页必须读取真实季状态并禁用写口，而不是只看 canDispatch。"""
    pheno = (ROOT / "frontend/js/views/pheno_view.js").read_text(encoding="utf-8")
    appjs = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")

    assert "seasonOpen" in appjs, "app.js 须从 seasons 计算当前季开放态"
    assert "seasonOpen" in pheno, "性状页须绑定真实季开放态"
    assert ":disabled" in pheno, "关季后保存按钮须禁用"
    assert "试验季已关闭" in pheno, "关季后性状页须显示锁定说明"


def test_season_view_states_pheno_write_lock():
    """试验季页须把关季真态与性状写口锁定同册说明，禁止只改状态文案。"""
    season_view = (ROOT / "frontend/js/views/season_view.js").read_text(encoding="utf-8")
    assert "关季后性状写口已锁" in season_view
    assert "关季性状互斥" in season_view
