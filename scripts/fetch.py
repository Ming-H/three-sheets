#!/usr/bin/env python3
"""three-sheets fetch · 东财 F10 三接口取数(免费/无鉴权/无额度)

一次拉近 8 个报告期,输出统一 JSON(单位:亿元)。字段映射契约见
../references/field-checklist.md(字段名 2026-12-03 用 300432 实测核对)。

    python3 fetch.py --code 300432 [--output out.json]
"""
import argparse
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime

BASE = "https://datacenter-web.eastmoney.com/api/data/v1/get"
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

# 统一 schema:标准名 -> F10 字段名。核心 13 字段 + 分析有用的扩展字段(全部实测非空)。
MAPPING = {
    "balance": {
        "reportName": "RPT_F10_FINANCE_GBALANCE",
        "fields": {
            # --- 核心体检字段 ---
            "monetary_funds": "MONETARYFUNDS",
            "short_loan": "SHORT_LOAN",
            "noncurrent_liab_1y": "NONCURRENT_LIAB_1YEAR",
            "long_loan": "LONG_LOAN",
            "accounts_rece": "ACCOUNTS_RECE",
            "inventory": "INVENTORY",
            "contract_liab": "CONTRACT_LIAB",
            # --- 扩展字段(增量拆表/行业定制/雷探测) ---
            "contract_asset": "CONTRACT_ASSET",
            "cip": "CIP",                              # 在建工程
            "fixed_asset": "FIXED_ASSET",
            "intangible_asset": "INTANGIBLE_ASSET",
            "goodwill": "GOODWILL",                    # 可能为 None
            "prepayment": "PREPAYMENT",
            "note_payable": "NOTE_PAYABLE",            # 应付票据(刚性兑付)
            "accounts_payable": "ACCOUNTS_PAYABLE",
            "notes_accounts_payable": "NOTE_ACCOUNTS_PAYABLE",
            "other_payable": "TOTAL_OTHER_PAYABLE",
            "lease_liab": "LEASE_LIAB",
            "useright_asset": "USERIGHT_ASSET",
            "trade_finasset": "TRADE_FINASSET_NOTFVTPL",
            "defer_income": "DEFER_INCOME",
            "unassign_profit": "UNASSIGN_RPOFIT",
            "capital_reserve": "CAPITAL_RESERVE",
            "share_capital": "SHARE_CAPITAL",
            "total_current_assets": "TOTAL_CURRENT_ASSETS",
            "total_current_liab": "TOTAL_CURRENT_LIAB",
            "total_noncurrent_liab": "TOTAL_NONCURRENT_LIAB",
            "total_assets": "TOTAL_ASSETS",
            "total_liabilities": "TOTAL_LIABILITIES",
            "total_equity": "TOTAL_EQUITY",
            "parent_equity": "TOTAL_PARENT_EQUITY",
        },
    },
    "income": {
        "reportName": "RPT_F10_FINANCE_GINCOME",
        "fields": {
            # --- 核心成绩单字段 ---
            "revenue": "TOTAL_OPERATE_INCOME",
            "operate_cost": "OPERATE_COST",
            "parent_netprofit": "PARENT_NETPROFIT",
            "deduct_netprofit": "DEDUCT_PARENT_NETPROFIT",
            "netprofit": "NETPROFIT",
            # --- 扩展字段 ---
            "operate_profit": "OPERATE_PROFIT",
            "total_profit": "TOTAL_PROFIT",
            "income_tax": "INCOME_TAX",
            "research_expense": "RESEARCH_EXPENSE",
            "sale_expense": "SALE_EXPENSE",
            "manage_expense": "MANAGE_EXPENSE",
            "finance_expense": "FINANCE_EXPENSE",
            "invest_income": "INVEST_INCOME",
            "other_income": "OTHER_INCOME",            # 政府补助常在此
            "basic_eps": "BASIC_EPS",
        },
    },
    "cashflow": {
        "reportName": "RPT_F10_FINANCE_GCASHFLOW",
        "fields": {
            # --- 核心验钞机字段 ---
            "sales_cash": "SALES_SERVICES",            # 不是 SALE_GOODS_SERVICES(恒空)
            "operate_cash_net": "NETCASH_OPERATE",
            "capex_cash": "CONSTRUCT_LONG_ASSET",
            # --- 扩展字段 ---
            "invest_cash_net": "NETCASH_INVEST",
            "finance_cash_net": "NETCASH_FINANCE",
            "buy_services_cash": "BUY_SERVICES",
            "tax_refund_cash": "RECEIVE_TAX_REFUND",
            "receive_loan": "RECEIVE_LOAN_CASH",
            "pay_debt": "PAY_DEBT_CASH",
            "accept_invest": "ACCEPT_INVEST_CASH",
            "dividend_interest_paid": "ASSIGN_DIVIDEND_PORFIT",
            "fx_effect": "RATE_CHANGE_EFFECT",
            "end_cce": "END_CCE",
        },
    },
}


def suffix(code: str) -> str:
    if code.startswith(("6", "9")):
        return f"{code}.SH"
    if code.startswith(("0", "2", "3")):
        return f"{code}.SZ"
    if code.startswith(("4", "8")):
        return f"{code}.BJ"
    return code


def fetch_table(secucode: str, report_name: str, fields: dict, page_size: int = 8) -> list:
    """拉一张表,返回按 REPORT_DATE 倒序的标准行列表(单位亿元)。"""
    q = urllib.parse.urlencode(
        {
            "reportName": report_name,
            "columns": "ALL",
            "filter": f'(SECUCODE="{secucode}")',
            "pageNumber": 1,
            "pageSize": page_size,
            "sortColumns": "REPORT_DATE",
            "sortTypes": -1,
            "source": "HSF10",
            "client": "PC",
        },
        quote_via=urllib.parse.quote,
    )
    req = urllib.request.Request(f"{BASE}?{q}", headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    rows = ((payload or {}).get("result") or {}).get("data") or []
    out = []
    for row in rows:
        item = {
            "period": (row.get("REPORT_DATE") or "")[:10],
            "report_type": row.get("REPORT_TYPE") or "",
            "notice_date": (row.get("NOTICE_DATE") or "")[:10],
            "name": row.get("SECURITY_NAME_ABBR") or "",
        }
        for std, f10 in fields.items():
            v = row.get(f10)
            item[std] = round(v / 1e8, 4) if isinstance(v, (int, float)) else None
        out.append(item)
    return out


def fetch_all(code: str) -> dict:
    """三表全取,单表失败降级不阻塞。"""
    secucode = suffix(code.strip())
    doc = {
        "meta": {
            "code": code.strip(),
            "secucode": secucode,
            "source": "eastmoney-f10",
            "fetched_at": datetime.now().isoformat(timespec="seconds"),
            "unit": "亿元",
        }
    }
    errors = []
    for key, cfg in MAPPING.items():
        try:
            doc[key] = fetch_table(secucode, cfg["reportName"], cfg["fields"])
        except Exception as e:
            doc[key] = []
            errors.append(f"{key}: {e}")
    doc["meta"]["errors"] = errors
    return doc


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--code", required=True, help="6 位股票代码")
    ap.add_argument("--output", default="-", help="输出 JSON 路径,默认 stdout")
    args = ap.parse_args()

    doc = fetch_all(args.code)
    if not any(doc.get(k) for k in ("balance", "income", "cashflow")):
        print(json.dumps({"ok": False, "errors": doc["meta"]["errors"]}, ensure_ascii=False), file=sys.stderr)
        return 1

    payload = json.dumps(doc, ensure_ascii=False, indent=2)
    if args.output == "-":
        print(payload)
    else:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(payload)
        print(f"✓ {args.code}: balance={len(doc['balance'])}期 income={len(doc['income'])}期 "
              f"cashflow={len(doc['cashflow'])}期 -> {args.output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
