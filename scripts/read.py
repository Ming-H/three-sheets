#!/usr/bin/env python3
"""three-sheets read · 三张表速读卡计算引擎(纯确定性,零 LLM 参与)

东财 F10 取数 → 单季差分 + 13 字段比率 + 衍生手法(定增探测/增量拆表/有息无息拆解)
→ 输出速读卡 markdown 与完整计算 JSON。判读(✅⚠️❌)由 Claude 按 SKILL.md 尺度做。

    python3 read.py --code 300432 [--output calc.json] [--quiet]
"""
import argparse
import json
import sys
from datetime import datetime

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from fetch import fetch_all  # noqa: E402

# 流量字段(累计披露,需差分成单季)
FLOW_FIELDS = [
    "revenue", "operate_cost", "parent_netprofit", "deduct_netprofit", "netprofit",
    "sales_cash", "operate_cash_net", "capex_cash", "research_expense",
]
# 时点字段(资产负债表,永不差分)
SNAPSHOT_FIELDS = [
    "monetary_funds", "short_loan", "noncurrent_liab_1y", "long_loan", "accounts_rece",
    "inventory", "contract_liab", "contract_asset", "cip", "fixed_asset",
    "notes_accounts_payable", "note_payable", "unassign_profit", "capital_reserve",
    "share_capital", "total_assets", "total_liabilities", "parent_equity",
    "total_current_assets", "total_current_liab", "goodwill",
]


def q_label(period: str) -> str:
    """'2026-09-30' -> '2026Q3'"""
    y, m = period.split("-")[0], int(period.split("-")[1])
    return f"{y}Q{(m - 1) // 3 + 1}"


def sub(a, b):
    return round(a - b, 4) if a is not None and b is not None else None


def ratio(a, b, pct=False):
    if a is None or b in (None, 0):
        return None
    v = a / b
    return round(v * 100, 2) if pct else round(v, 4)


def diff_single_quarters(rows: list, fields: list) -> dict:
    """累计口径差分成单季。rows 按 REPORT_DATE 倒序(最新在前)。"""
    rows = [r for r in rows if r.get("period")]
    quarters = {}  # qlabel -> {field: 单季值}
    for i, r in enumerate(rows):
        m = int(r["period"].split("-")[1])
        if m == 3:  # Q1 累计即单季
            quarters[q_label(r["period"])] = {f: r.get(f) for f in fields}
        elif i + 1 < len(rows):
            prev = rows[i + 1]
            quarters[q_label(r["period"])] = {
                f: sub(r.get(f), prev.get(f)) for f in fields
            }
    return quarters


def yoy_series(quarters: dict, field: str, n=4) -> list:
    """近 n 个单季的值与同比(需去年同季存在)。"""
    labels = sorted(quarters.keys(), reverse=True)[:n]
    out = []
    for lb in labels:
        y, q = lb[:4], lb[-1]
        prev_lb = f"{int(y) - 1}Q{q}"
        cur, prev = quarters[lb].get(field), quarters.get(prev_lb, {}).get(field)
        out.append({
            "quarter": lb,
            "value": cur,
            "yoy_pct": ratio(sub(cur, prev), abs(prev), pct=True) if cur is not None and prev not in (None, 0) else None,
        })
    return out


def qoq_pct(quarters: dict, field: str) -> dict:
    """最新单季环比(相对上一单季)。"""
    labels = sorted(quarters.keys(), reverse=True)
    if len(labels) < 2:
        return {}
    cur, prev = quarters[labels[0]].get(field), quarters[labels[1]].get(field)
    return {"quarter": labels[0], "value": cur, "prev": prev,
            "qoq_pct": ratio(sub(cur, prev), abs(prev), pct=True) if cur is not None and prev not in (None, 0) else None}


def gm_series(quarters: dict, n=4) -> list:
    """单季毛利率序列(必须单季差分后算,累计口径会失真)。"""
    out = []
    for item in yoy_series(quarters, "revenue", n):
        q = quarters[item["quarter"]]
        gm = ratio(sub(q.get("revenue"), q.get("operate_cost")), q.get("revenue"), pct=True)
        out.append({"quarter": item["quarter"], "gm_pct": gm})
    return out


def balance_deriv(bal_rows: list) -> dict:
    """资产负债表衍生比率(最新期)。"""
    if not bal_rows:
        return {}
    b = bal_rows[0]
    short_debt = (b.get("short_loan") or 0) + (b.get("noncurrent_liab_1y") or 0) or None
    int_debt = (short_debt or 0) + (b.get("long_loan") or 0) or None
    return {
        "period": b["period"],
        "short_debt": round(short_debt, 4) if short_debt else None,
        "interest_bearing_debt": round(int_debt, 4) if int_debt else None,
        "cash_short_debt_cover": ratio(b.get("monetary_funds"), short_debt),
        "int_debt_ratio_pct": ratio(int_debt, b.get("total_assets"), pct=True),
        "debt_asset_ratio_pct": ratio(b.get("total_liabilities"), b.get("total_assets"), pct=True),
        "current_ratio": ratio(b.get("total_current_assets"), b.get("total_current_liab")),
        # 速动口径与同花顺 F10 对齐:流动资产 - 存货 - 合同资产 - 预付款(造船/工程类后两项是锁死资产)
        "quick_ratio": ratio(
            sub(sub(sub(b.get("total_current_assets"), b.get("inventory")),
                    b.get("contract_asset")), b.get("prepayment")),
            b.get("total_current_liab")),
        "goodwill": b.get("goodwill"),
        "cip_to_fixed_pct": ratio(b.get("cip"), b.get("fixed_asset"), pct=True),
    }


def incremental_analysis(bal_rows: list) -> dict:
    """增量资产负债表拆解:最新期 vs 最近年报期(12-31,即"年初");无年报期则退化用最老期。"""
    if len(bal_rows) < 2:
        return {}
    new = bal_rows[0]
    annual = [r for r in bal_rows[1:] if r["period"].endswith("-12-31")]
    old = annual[0] if annual else bal_rows[-1]
    fields = [f for f in SNAPSHOT_FIELDS if f not in ("total_assets", "total_liabilities", "parent_equity")]
    asset_side, liab_side = {}, {}
    for f in fields:
        d = sub(new.get(f), old.get(f))
        if d is None:
            continue
        if f in ("unassign_profit", "capital_reserve", "share_capital"):
            continue  # 权益侧单独算
        (liab_side if f in ("short_loan", "noncurrent_liab_1y", "long_loan", "notes_accounts_payable",
                            "note_payable", "other_payable", "contract_liab", "lease_liab",
                            "total_current_liab") else asset_side)[f] = d
    d_assets = sub(new.get("total_assets"), old.get("total_assets"))
    d_liab = sub(new.get("total_liabilities"), old.get("total_liabilities"))
    d_equity = sub(new.get("parent_equity"), old.get("parent_equity"))
    d_int = sub(sub((new.get("short_loan") or 0) + (new.get("noncurrent_liab_1y") or 0) + (new.get("long_loan") or 0),
                    (old.get("short_loan") or 0) + (old.get("noncurrent_liab_1y") or 0) + (old.get("long_loan") or 0)), 0)
    top = lambda d, n=6: dict(sorted(d.items(), key=lambda kv: abs(kv[1] or 0), reverse=True)[:n])
    return {
        "from_period": old["period"], "to_period": new["period"],
        "delta_assets": d_assets, "delta_liabilities": d_liab, "delta_equity": d_equity,
        "asset_side_top": top(asset_side), "liab_side_top": top(liab_side),
        "equity_side": {"利润与储备": sub(new.get("unassign_profit"), old.get("unassign_profit")),
                        "资本公积": sub(new.get("capital_reserve"), old.get("capital_reserve")),
                        "股本": sub(new.get("share_capital"), old.get("share_capital"))},
        "liab_increment_int_debt_pct": ratio(d_int, d_liab, pct=True) if d_liab and d_liab > 0 else None,
    }


def placement_detect(bal_rows: list) -> list:
    """定增/股权融资探测:逐期 Δ资本公积 与 Δ股本(techniques.md 手法三)。"""
    events = []
    for i in range(len(bal_rows) - 1):
        new, old = bal_rows[i], bal_rows[i + 1]
        d_res, d_cap = sub(new.get("capital_reserve"), old.get("capital_reserve")), sub(new.get("share_capital"), old.get("share_capital"))
        if d_res and d_res > 0.5 and d_cap and d_cap > 0:  # 阈值:公积增>0.5亿且股本增
            price = round((d_res + d_cap) / d_cap, 2)  # 元/股(亿元/亿股)
            nav = ratio(new.get("parent_equity"), new.get("share_capital")) or 0
            events.append({"period": new["period"], "raise_yi": round(d_res + d_cap, 2),
                           "new_shares_yi": round(d_cap, 4), "issue_price": price,
                           "premium_to_nav": round(price / nav, 1) if nav else None})
    return events


def stress_decompress(bal: list, npc_ratio, operate_net, incremental: dict) -> dict:
    """难看解压器:现金覆盖<1×或资产负债率>70%时,用三证据判定难看性质(SKILL.md §四)。
    e1 造血=累计经营净额>0且净现比>1;e2 需求拉动=合同负债年内上升;e3 产业链输血=负债增量有息占比<50%。"""
    if not bal:
        return {}
    b0 = bal[0]
    cover = ratio(b0.get("monetary_funds"),
                  (b0.get("short_loan") or 0) + (b0.get("noncurrent_liab_1y") or 0) or None)
    dar = ratio(b0.get("total_liabilities"), b0.get("total_assets"), pct=True)
    triggered = (cover is not None and cover < 1) or (dar is not None and dar > 70)
    if not triggered:
        return {"triggered": False}
    annual = [r for r in bal[1:] if r["period"].endswith("-12-31")]
    old = annual[0] if annual else bal[-1]
    cl_delta = sub(b0.get("contract_liab"), old.get("contract_liab"))
    int_pct = incremental.get("liab_increment_int_debt_pct") if (incremental.get("delta_liabilities") or 0) > 0 else None
    e1 = (operate_net is not None and operate_net > 0) and (npc_ratio is not None and npc_ratio > 1)
    e2 = cl_delta is not None and cl_delta > 0
    e3 = int_pct is not None and int_pct < 50
    n_ok = sum([e1, e2, e3])
    kind = "扩张性难看" if n_ok == 3 else ("衰退性难看" if n_ok <= 1 else "混合/待证")
    return {
        "triggered": True, "kind": kind, "evidence": {
            "造血(经营净额>0且净现比>1)": e1,
            "需求拉动(合同负债年内上升)": e2,
            "产业链输血(负债增量有息占比<50%)": e3,
        }, "contract_liab_delta": cl_delta, "verdict_note":
            "三证齐备=为未来难看(产能弹性);≤1证=为生存难看" if triggered else "",
    }


def phase_typing(capex_vs_ocf, incremental: dict) -> dict:
    """投入期/收获期分型:资本开支/经营净额 × 钱去哪了(增量资产:产能 vs 应收)。"""
    a = incremental.get("asset_side_top") or {}
    to_capacity = round((a.get("cip") or 0) + (a.get("fixed_asset") or 0), 2)
    to_rece = round(a.get("accounts_rece") or 0, 2)
    if capex_vs_ocf is not None and capex_vs_ocf > 1:
        phase = "投入期(钱→产能)" if to_capacity > to_rece else "垫资续命期(钱→应收)"
    elif capex_vs_ocf is not None and capex_vs_ocf > 0.5:
        phase = "收获期+中期扩产"
    else:
        phase = "收获期(当期兑现)"
    return {
        "phase": phase, "capex_vs_ocf": capex_vs_ocf,
        "increment_to_capacity": to_capacity, "increment_to_receivable": to_rece,
    }


def build_calc(doc: dict) -> dict:
    inc_q = diff_single_quarters(doc.get("income", []), FLOW_FIELDS)
    cf_q = diff_single_quarters(doc.get("cashflow", []), FLOW_FIELDS)
    bal = doc.get("balance", [])
    latest_inc = doc["income"][0] if doc.get("income") else {}
    latest_cf = doc["cashflow"][0] if doc.get("cashflow") else {}

    # TTM 归母与简化 ROE
    labels = sorted(inc_q.keys(), reverse=True)[:4]
    ttm_parent = round(sum(inc_q[lb]["parent_netprofit"] or 0 for lb in labels), 2) if labels else None
    b0 = bal[0] if bal else {}
    roe = ratio(ttm_parent, b0.get("parent_equity"), pct=True) if ttm_parent is not None else None

    # 应收/存货增速 vs 营收增速(最新期同比,用第二新期作基线近似:F10 明细自带 _YOY 但我们按自算口径)
    inc_a = incremental_analysis(bal)
    npc_r = ratio(latest_cf.get("operate_cash_net"), latest_inc.get("netprofit"))
    capex_r = ratio(latest_cf.get("capex_cash"), latest_cf.get("operate_cash_net"))

    # ── 进阶五指标(2026-12-03 吸收自同花顺综合能力表;简化口径,零额外调用) ──
    labels4 = sorted(inc_q.keys(), reverse=True)[:4]
    ttm_rev = round(sum(inc_q[lb]["revenue"] or 0 for lb in labels4), 2)
    ttm_cost = round(sum(inc_q[lb]["operate_cost"] or 0 for lb in labels4), 2)
    ttm_deduct = round(sum(inc_q[lb]["deduct_netprofit"] or 0 for lb in labels4), 2)
    b0 = bal[0]
    days = lambda bal_val, base: round(360 * bal_val / base, 1) if bal_val and base else None
    inv_days = days(b0.get("inventory"), ttm_cost)
    rece_days = days(b0.get("accounts_rece"), ttm_rev)
    pay_days = days(b0.get("notes_accounts_payable"), ttm_cost)
    ccc = round(inv_days + rece_days - pay_days, 1) if None not in (inv_days, rece_days, pay_days) else None
    total_profit, fin_exp = latest_inc.get("total_profit"), latest_inc.get("finance_expense")
    int_paid = latest_inc.get("interest_expense") or 0
    ebit = round((total_profit or 0) + (fin_exp or 0), 2)
    tax_rate = ratio(latest_inc.get("income_tax"), total_profit)
    int_debt_now = round(((b0.get("short_loan") or 0) + (b0.get("noncurrent_liab_1y") or 0) + (b0.get("long_loan") or 0)), 2)
    capital_base = round(int_debt_now + (b0.get("parent_equity") or 0), 2) or None
    advanced = {
        "deduct_roe_simple_pct": ratio(ttm_deduct, b0.get("parent_equity"), pct=True),  # 扣非ROE(期末权益简化口径)
        "roic_pct": ratio(round(ebit * (1 - (tax_rate / 100 if tax_rate else 0)), 2), capital_base, pct=True) if capital_base else None,
        "ccc_days": ccc,  # 简化CCC=存货+应收-应付周转天数(TTM口径);负值=下游垫资运营
        "fcf_yi": sub(latest_cf.get("operate_cash_net"), latest_cf.get("capex_cash")),  # 自由现金流=经营净额-资本开支
        "interest_cover": round(ebit / fin_exp, 2) if fin_exp else None,  # 已获利息倍数=EBIT/财务费用
        "_note": "CCC/ROIC/扣非ROE 为简化口径,与同花顺综合能力表存在加权/平均余额口径差",
    }
    return {
        "meta": doc["meta"],
        "latest": {
            "period": b0.get("period") or latest_inc.get("period"),
            "report_type": b0.get("report_type") or latest_inc.get("report_type"),
            "notice_date": b0.get("notice_date") or latest_inc.get("notice_date"),
        },
        "score_sheet": {  # 成绩单(利润表)
            "revenue_4q": yoy_series(inc_q, "revenue"),
            "parent_netprofit_4q": yoy_series(inc_q, "parent_netprofit"),
            "deduct_netprofit_4q": yoy_series(inc_q, "deduct_netprofit"),
            "gm_4q": gm_series(inc_q),
            "parent_qoq": qoq_pct(inc_q, "parent_netprofit"),
            "deduct_ratio_pct": ratio(latest_inc.get("deduct_netprofit"), latest_inc.get("parent_netprofit"), pct=True),
            "research_ratio_pct": ratio(latest_inc.get("research_expense"), latest_inc.get("revenue"), pct=True),
            "ttm_parent_netprofit": ttm_parent,
            "simple_roe_pct": roe,
        },
        "cash_check": {  # 验钞机(现金流量表)
            "operate_cash_net_4q": yoy_series(cf_q, "operate_cash_net"),
            "sales_cash_4q": yoy_series(cf_q, "sales_cash"),
            "capex_4q": yoy_series(cf_q, "capex_cash"),
            "npc_ratio": npc_r,
            "cash_ratio": ratio(latest_cf.get("sales_cash"), latest_inc.get("revenue")),
            "capex_vs_ocf": capex_r,
            "fx_effect": latest_cf.get("fx_effect"),
        },
        "health": balance_deriv(bal),  # 体检报告(资产负债表)
        "techniques": {  # 衍生手法
            "incremental": inc_a,
            "placement_events": placement_detect(bal),
        },
        "advanced": advanced,
        "stress_decompress": stress_decompress(
            bal, npc_r, latest_cf.get("operate_cash_net"), inc_a),
        "phase": phase_typing(capex_r, inc_a),
        "snapshot_3p": {  # 资产负债表三时点快照(最新/上季/最老期)
            f["period"] if f.get("period") else f"t{i}": {
                k: f.get(k) for k in SNAPSHOT_FIELDS
            } for i, f in enumerate(bal[:3]) if f
        },
        "raw": {k: doc.get(k, []) for k in ("balance", "income", "cashflow")},  # 全字段原样保留供深挖
    }


FIELD_CN = {
    "monetary_funds": "货币资金", "short_loan": "短期借款", "noncurrent_liab_1y": "一年内到期",
    "long_loan": "长期借款", "accounts_rece": "应收账款", "inventory": "存货",
    "contract_liab": "合同负债", "contract_asset": "合同资产", "cip": "在建工程",
    "fixed_asset": "固定资产", "intangible_asset": "无形资产", "prepayment": "预付款项",
    "note_payable": "应付票据", "accounts_payable": "应付账款",
    "notes_accounts_payable": "应付票据及账款", "other_payable": "其他应付款",
    "lease_liab": "租赁负债", "useright_asset": "使用权资产",
    "trade_finasset": "交易性金融资产", "defer_income": "递延收益",
    "unassign_profit": "未分配利润", "capital_reserve": "资本公积", "share_capital": "股本",
    "total_current_assets": "流动资产", "total_current_liab": "流动负债",
    "total_noncurrent_liab": "非流动负债", "goodwill": "商誉",
}


def fmt(v, unit="亿", nd=2):
    if v is None:
        return "--"
    return f"{v:,.{nd}f}{unit}"


def card_markdown(c: dict) -> str:
    m = c["meta"]
    L = c["latest"]
    b0raw = (c["raw"]["balance"][0] or {}) if c["raw"]["balance"] else {}
    stock_name = b0raw.get("name") or m.get("code")
    lines = [f"# {stock_name}({m['code']}) 三张表速读卡", ""]
    lines.append(f"数据源:东财F10({m['fetched_at']}) | 最新报告期:**{L.get('period')} {L.get('report_type','')}**(披露 {L.get('notice_date','--')}) | 单位:亿元")
    lines.append("")

    s = c["score_sheet"]
    lines += ["## 一、成绩单(利润表·近4单季)", "",
              "| 单季 | 营收 | 同比 | 毛利率 | 归母 | 同比 | 扣非 | 同比 |",
              "|---|---|---|---|---|---|---|---|"]
    gm = {g["quarter"]: g["gm_pct"] for g in s["gm_4q"]}
    ded = {d["quarter"]: d for d in s["deduct_netprofit_4q"]}
    for r, p in zip(s["revenue_4q"], s["parent_netprofit_4q"]):
        q = r["quarter"]
        lines.append(f"| {q} | {fmt(r['value'])} | {fmt(r['yoy_pct'],'%',1)} | {fmt(gm.get(q),'%',1)} | "
                     f"{fmt(p['value'])} | {fmt(p['yoy_pct'],'%',1)} | {fmt(ded.get(q,{}).get('value'))} | {fmt(ded.get(q,{}).get('yoy_pct'),'%',1)} |")
    qo = s["parent_qoq"]
    lines += ["",
              f"最新单季归母环比:**{fmt(qo.get('qoq_pct'),'%',1)}** | 扣非占比:{fmt(s['deduct_ratio_pct'],'%',1)} | "
              f"研发费用率:{fmt(s['research_ratio_pct'],'%',1)} | TTM归母:{fmt(s['ttm_parent_netprofit'])} | "
              f"简化ROE(TTM/期末权益):{fmt(s['simple_roe_pct'],'%',1)}", ""]

    k = c["cash_check"]
    lines += ["## 二、验钞机(现金流量表)", "",
              "| 单季 | 经营净额 | 销售收现 | 资本开支 |", "|---|---|---|---|"]
    for o, sa, cx in zip(k["operate_cash_net_4q"], k["sales_cash_4q"], k["capex_4q"]):
        lines.append(f"| {o['quarter']} | {fmt(o['value'])} | {fmt(sa['value'])} | {fmt(cx['value'])} |")
    lines += ["",
              f"**净现比:{fmt(k['npc_ratio'],'',2)}** | **收现比:{fmt(k['cash_ratio'],'',2)}** | "
              f"资本开支/经营净额:{fmt(k['capex_vs_ocf'],'',2)} | 汇率影响:{fmt(k['fx_effect'])}", ""]

    h = c["health"]
    if h:
        lines += ["## 三、体检报告(资产负债表)", "",
                  f"- 货币资金 **{fmt((c['raw']['balance'][0] or {}).get('monetary_funds'))}** vs 短债(短借+一年内到期) **{fmt(h['short_debt'])}** → 现金覆盖 **{fmt(h['cash_short_debt_cover'],'×',2)}**",
                  f"- 有息负债 **{fmt(h['interest_bearing_debt'])}** | 有息负债率 **{fmt(h['int_debt_ratio_pct'],'%',1)}** | 资产负债率 {fmt(h['debt_asset_ratio_pct'],'%',1)}(拆开看:高负债率≠雷,看有息占比)",
                  f"- 流动比率 {fmt(h['current_ratio'],'',2)} | 速动比率 {fmt(h['quick_ratio'],'',2)}(口径:扣存货+合同资产+预付,与同花顺对齐)",
                  f"- 合同负债 **{fmt((c['raw']['balance'][0] or {}).get('contract_liab'))}** | 合同资产 {fmt((c['raw']['balance'][0] or {}).get('contract_asset'))} | 在建工程/固定资产 {fmt(h['cip_to_fixed_pct'],'%',1)}",
                  f"- 商誉:{fmt(h['goodwill'])}", ""]

    sd = c.get("stress_decompress") or {}
    if sd.get("triggered"):
        ev = " | ".join(f"{'✅' if v else '❌'}{k.split('(')[0]}" for k, v in sd["evidence"].items())
        lines += [f"- **难看解压:{sd['kind']}**({ev})",
                  f"  - 三证齐备=为未来难看(产能弹性,投资上往往是折扣价);≤1证=为生存难看", ""]
    ph = c.get("phase") or {}
    if ph:
        lines += [f"- **分型:{ph['phase']}** | 资本开支/经营净额 {fmt(ph['capex_vs_ocf'],'×',2)} | "
                  f"增量资金去向:产能 {fmt(ph['increment_to_capacity'])} vs 应收 {fmt(ph['increment_to_receivable'])}",
                  f"  - 投入期价值=未来产能释放(验收点:转固后毛利率+订单);收获期价值=当期兑现(验证点:增速持续性)", ""]
    a = c.get("advanced") or {}
    if a:
        ccc_v = a.get("ccc_days")
        ccc_tag = "→ 负值=下游给你垫资运营(产业链统治力)" if (ccc_v is not None and ccc_v < 0) else ""
        lines += [f"- **进阶**:扣非ROE(简化) {fmt(a.get('deduct_roe_simple_pct'),'%',1)} | ROIC {fmt(a.get('roic_pct'),'%',1)} | "
                  f"**CCC {fmt(ccc_v,'天',1)}**(简化口径,看正负方向) {ccc_tag}",
                  f"  自由现金流 {fmt(a.get('fcf_yi'))} | 已获利息倍数 {fmt(a.get('interest_cover'),'×',2)}"
                  f"(FCF 投入期为负=常态,看收敛;利息倍数>3 安全)", ""]

    t = c["techniques"]
    if t["placement_events"]:
        lines += ["## 四·A 定增/股权融资探测", ""]
        for e in t["placement_events"]:
            lines.append(f"- {e['period']}:募资约 **{fmt(e['raise_yi'])}**,新增 {e['new_shares_yi']:.4f} 亿股,"
                         f"发行价≈**{e['issue_price']} 元/股**,溢价(对每股净资产)**{e['premium_to_nav']}×**")
        lines.append("")
    inc_a = t["incremental"]
    if inc_a.get("delta_assets") is not None:
        lines += ["## 四·B 增量资产负债表拆解(最新期 vs %s)" % inc_a["from_period"], "",
                  f"资产 **{inc_a['delta_assets']:+,.1f}** = 负债 **{inc_a['delta_liabilities']:+,.1f}** + 权益 **{inc_a['delta_equity']:+,.1f}**",
                  "",
                  "- 资产端增量Top:" + " | ".join(f"{FIELD_CN.get(k, k)} {v:+,.1f}" for k, v in inc_a["asset_side_top"].items()),
                  "- 负债端增量Top:" + " | ".join(f"{FIELD_CN.get(k, k)} {v:+,.1f}" for k, v in inc_a["liab_side_top"].items()),
                  f"- 负债增量中有息占比:**{fmt(inc_a['liab_increment_int_debt_pct'],'%',1)}**(低=主要靠产业链无息占款,扩张质量高)",
                  f"- 权益增量:利润与储备 {inc_a['equity_side']['利润与储备']:+,.1f} | 资本公积 {inc_a['equity_side']['资本公积']:+,.1f} | 股本 {inc_a['equity_side']['股本']:+,.2f}",
                  ""]

    lines += ["## 五、五步动线数据(Claude 按 SKILL.md 尺度判读 ✅⚠️❌)", "",
              f"① 赚钱:最新单季归母 {fmt(qo.get('value'))},环比 {fmt(qo.get('qoq_pct'),'%',1)}(4季形态由上表判:连续同向/拐点/锯齿)",
              f"② 真钱:净现比 {fmt(k['npc_ratio'],'',2)},收现比 {fmt(k['cash_ratio'],'',2)}",
              f"③ 会死吗:现金覆盖短债 {fmt(h.get('cash_short_debt_cover'),'×',2) if h else '--'}(月均经营净额 {fmt((k['operate_cash_net_4q'][0]['value'] or 0)/3 if k['operate_cash_net_4q'] else None)})",
              f"④ 藏雷:应收 {fmt(b0raw.get('accounts_rece'))} | 存货 {fmt(b0raw.get('inventory'))}(增速对比营收增速,由Claude判)",
              f"⑤ 前瞻:合同负债 {fmt(b0raw.get('contract_liab'))} | 在建工程/固定资产 {fmt(h.get('cip_to_fixed_pct'),'%',1) if h else '--'}",
              "", "> 非投资建议 | three-sheets v1 · 数据:东方财富 Choice F10", ""]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--code", required=True)
    ap.add_argument("--output", help="完整计算 JSON 落盘路径")
    ap.add_argument("--quiet", action="store_true", help="不打印速读卡")
    args = ap.parse_args()

    doc = fetch_all(args.code)
    if not any(doc.get(k) for k in ("balance", "income", "cashflow")):
        print(json.dumps({"ok": False, "errors": doc["meta"]["errors"]}, ensure_ascii=False), file=sys.stderr)
        return 1

    calc = build_calc(doc)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(calc, f, ensure_ascii=False, indent=2)
        print(f"✓ 计算结果 -> {args.output}", file=sys.stderr)
    if not args.quiet:
        print(card_markdown(calc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
