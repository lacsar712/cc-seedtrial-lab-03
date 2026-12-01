"""性状记载。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from auth import AuthHeader, require_dispatcher, require_user
from db import SEASON_PHENO_LOCK_KEY, connect, immediate_tx, now_iso, season_pheno_lock_holder, write_audit
from models import phenotype_plausible

router = APIRouter(tags=["phenotype"])


class PhenotypeIn(BaseModel):
    plot_id: int
    trait_code: str
    value_num: float
    note: str = ""


class PhenotypeBatchIn(BaseModel):
    plot_id: int
    readings: list[dict] = Field(min_length=1)


@router.get("/api/traits")
def list_traits(authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute("SELECT * FROM trait_defs ORDER BY id").fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/api/phenotypes")
def list_phenotypes(authorization: AuthHeader, season_id: int | None = None, plot_id: int | None = None):
    require_user(authorization)
    with connect() as conn:
        if plot_id:
            rows = conn.execute(
                """SELECT pr.*, fp.plot_code FROM phenotype_records pr
                   JOIN field_plots fp ON fp.id=pr.plot_id
                   WHERE pr.plot_id=? ORDER BY pr.id DESC""",
                (plot_id,),
            ).fetchall()
        elif season_id:
            rows = conn.execute(
                """SELECT pr.*, fp.plot_code FROM phenotype_records pr
                   JOIN field_plots fp ON fp.id=pr.plot_id
                   WHERE fp.season_id=? ORDER BY pr.id DESC LIMIT 400""",
                (season_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT pr.*, fp.plot_code FROM phenotype_records pr
                   JOIN field_plots fp ON fp.id=pr.plot_id
                   ORDER BY pr.id DESC LIMIT 200"""
            ).fetchall()
    return {"items": [dict(r) for r in rows]}


def _pheno_write_gate(conn, plot, user: str) -> str | None:
    """关季性状互斥闸：同一事务内校验季真态与锁持有。

    返回 None 表示允许落正式行；返回冲突文案表示争用——此时争用痕已写入，
    调用方须先提交事务（保留痕）再抛出，正式性状行不得写入。
    季已关则直接抛出，整笔事务回滚，正式性状行零增。
    """
    holder = season_pheno_lock_holder(conn)
    if holder and holder != user:
        write_audit(conn, user, "关季争用痕", SEASON_PHENO_LOCK_KEY, {"holder": holder})
        return "关季性状互斥被他人持有，禁止写入正式性状"
    season = conn.execute("SELECT status FROM trial_seasons WHERE id=?", (plot["season_id"],)).fetchone()
    if not season:
        raise HTTPException(404, "试验季不存在")
    if season["status"] != "open":
        raise HTTPException(409, "试验季已关闭，禁止记载")
    return None


@router.post("/api/phenotypes")
def record_phenotype(body: PhenotypeIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    if not phenotype_plausible(body.trait_code, body.value_num):
        raise HTTPException(400, "性状数值超出合理区间")
    cur_id = None
    blocked = None
    with connect() as conn:
        with immediate_tx(conn):
            plot = conn.execute("SELECT * FROM field_plots WHERE id=?", (body.plot_id,)).fetchone()
            if not plot:
                raise HTTPException(404, "小区不存在")
            trait = conn.execute("SELECT id FROM trait_defs WHERE code=?", (body.trait_code,)).fetchone()
            if not trait:
                raise HTTPException(404, "性状未定义")
            blocked = _pheno_write_gate(conn, plot, user)
            if blocked is None:
                cur = conn.execute(
                    """INSERT INTO phenotype_records(plot_id,trait_code,value_num,observer,observed_at,note)
                       VALUES (?,?,?,?,?,?)""",
                    (body.plot_id, body.trait_code, body.value_num, user, now_iso(), body.note),
                )
                cur_id = cur.lastrowid
                write_audit(conn, user, "性状记载", body.trait_code, {"plot_id": body.plot_id, "v": body.value_num})
    if blocked:
        raise HTTPException(409, blocked)
    return {"id": cur_id}


@router.post("/api/phenotypes/batch")
def batch_phenotype(body: PhenotypeBatchIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    ids = []
    blocked = None
    with connect() as conn:
        with immediate_tx(conn):
            plot = conn.execute("SELECT * FROM field_plots WHERE id=?", (body.plot_id,)).fetchone()
            if not plot:
                raise HTTPException(404, "小区不存在")
            # 整批先校验，再落正式行；任一关季/争用/越界则整批零增
            for rd in body.readings:
                tc = rd.get("trait_code")
                vn = float(rd.get("value_num"))
                if not phenotype_plausible(tc, vn):
                    raise HTTPException(400, f"性状 {tc} 数值不合理")
            blocked = _pheno_write_gate(conn, plot, user)
            if blocked is None:
                for rd in body.readings:
                    tc = rd.get("trait_code")
                    vn = float(rd.get("value_num"))
                    cur = conn.execute(
                        """INSERT INTO phenotype_records(plot_id,trait_code,value_num,observer,observed_at,note)
                           VALUES (?,?,?,?,?,?)""",
                        (body.plot_id, tc, vn, user, now_iso(), rd.get("note") or ""),
                    )
                    ids.append(cur.lastrowid)
                write_audit(conn, user, "批量性状记载", f"plot:{body.plot_id}", {"n": len(ids)})
    if blocked:
        raise HTTPException(409, blocked)
    return {"ids": ids}


@router.get("/api/phenotypes/aggregate/{season_id}/{variety_id}")
def aggregate_variety(season_id: int, variety_id: int, authorization: AuthHeader):
    """按品种聚合各性状均值，供 DUS 参考。"""
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT pr.trait_code, AVG(pr.value_num) avg_v, COUNT(*) n,
                      MIN(pr.value_num) min_v, MAX(pr.value_num) max_v
               FROM phenotype_records pr
               JOIN field_plots fp ON fp.id=pr.plot_id
               JOIN trial_entries te ON te.id=fp.entry_id
               WHERE fp.season_id=? AND te.variety_id=?
               GROUP BY pr.trait_code""",
            (season_id, variety_id),
        ).fetchall()
    return {"items": [dict(r) for r in rows]}
