import argparse
from contextlib import closing
import hashlib
import json
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone
from getpass import GetPassWarning, getpass
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import os
from pathlib import Path
import time
import warnings
import webbrowser
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

from accounts import ACCOUNTS, AUTO_ACCOUNTS, BUY_STAGES, check_account, read_trades
import mobile_api
import snapshots
import trader
import trader_kr
import webauth
from stock_auto import LIVE, Namuh, post

KST = timezone(timedelta(hours=9))
BALANCE_PATH = "/stockauto/balance"
HISTORY_PATH = "/stockauto/history"
JOURNAL_PATH = "/stockauto/journal"
RULES_PATH = "/stockauto/rules"
LOGIN_PATH = "/stockauto/login"
LOGOUT_PATH = "/stockauto/logout"
PWA_DIR = Path(__file__).resolve().parent / "pwa"
# 로그인 없이 제공하는 PWA 파일(계좌 정보 없음). 매니페스트는 쿠키 없이 요청되므로 공개여야 합니다.
PWA_FILES = {
    "/stockauto/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json", "no-cache"),
    "/stockauto/sw.js": ("sw.js", "text/javascript; charset=utf-8", "no-cache"),
    "/stockauto/pwa.js": ("pwa.js", "text/javascript; charset=utf-8", "no-cache"),
    "/stockauto/offline": ("offline.html", "text/html; charset=utf-8", "no-cache"),
    "/stockauto/icons/icon-192.png": ("icon-192.png", "image/png", "public, max-age=86400"),
    "/stockauto/icons/icon-512.png": ("icon-512.png", "image/png", "public, max-age=86400"),
    "/stockauto/icons/icon-maskable-512.png": ("icon-maskable-512.png", "image/png", "public, max-age=86400"),
    "/stockauto/icons/apple-touch-icon.png": ("apple-touch-icon.png", "image/png", "public, max-age=86400"),
}
CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; worker-src 'self'; "
       "manifest-src 'self'; img-src 'self'; connect-src 'self'; form-action 'self'; "
       "frame-ancestors 'none'; base-uri 'none'")
BALANCE_API = "/krstock/inquiry/v1/balance"
EXAMPLE_BALANCE = (
    dict(dca=5000000, nxt_dd_dca=5000000, nxt2_dd_dca=5000000, drn_pbl_amt=5000000, tot_aet_amt=12700000,
         nas_amt=12700000, tot_byn_amt=7000000, tot_eal_amt=7700000, tot_eal_pls=700000, pft_rt=10.0),
    [dict(iem_nm="삼성전자", iem_cd="005930", itg_bnc_qty=30, phs_pr=70000, now_pr=75000,
          eal_amt=2250000, eal_pls_amt=150000, pft_rt=7.14),
     dict(iem_nm="SK하이닉스", iem_cd="000660", itg_bnc_qty=20, phs_pr=185000, now_pr=170000,
          eal_amt=3400000, eal_pls_amt=-300000, pft_rt=-8.11)],
)


def balance_view(broker):
    """broker.account_key 계좌(1 주계좌, 2 퀀트투자용, 3 모의투자용)의 잔액·보유 현황. (요약, 보유종목) 반환."""
    account = check_account(post, LIVE, broker.auth(), broker.account_key)
    fields = {"act_no": account, "bnc_bse_cd": "5", "ltg_aot_dit_cd": "1", "aet_bse": "1",
              "qut_dit_cd": "KRX", "aly_qut_cd": "1"}
    holdings, seen, headers, summary = [], set(), {}, None
    for _ in range(30):
        time.sleep(0.3)
        result, response_headers = post(broker.base + BALANCE_API, data={"Input_0": fields},
                                        token=broker.auth(), headers=headers, include_headers=True)
        page = result.get("Output_0")
        code = str(result.get("rsp_cd") or "")
        message = str(result.get("rsp_msg") or "").replace(account, "****")
        if not isinstance(page, dict):
            raise RuntimeError(f"나무 조회 응답 ({code}) {message}".strip())
        summary = summary or page
        rows = result.get("Output_1") or []
        if not all(isinstance(row, dict) for row in rows):
            raise RuntimeError(f"나무 조회 응답 형식 오류 ({code})")
        holdings.extend(rows)
        if response_headers.get("cts_flag", "").upper() != "Y":
            return summary, holdings
        cursor = response_headers.get("cts", "")
        if not cursor or cursor in seen:
            break
        seen.add(cursor)
        headers = {"cts": cursor, "cts_flag": "Y"}
    raise RuntimeError("나무 연속조회가 끝나지 않았습니다. 잔고를 모두 가져오지 못했습니다.")


OVERSEAS_API = "/gbstock/inquiry/v1/balance"
EXAMPLE_OVERSEAS = (
    dict(abk_amt=7000000, eal_amt_sum=6000000, eal_pls_sum_amt=-1000000, krw_pft_rt=-14.29,
         krw_dca=300000, tot_aet_amt=6300000),
    [dict(iem_cd="QQQ", iem_nm="인베스코 QQQ", fc_sec_trd_nat_nm="미국", cns_bse_bnc_qty=10,
          phs_uit_pr=700000, fc_phs_uit_pr=520.0, end_pr=600000, fc_sec_end_pr=446.5,
          krw_eal_amt=6000000, krw_eal_pls_amt=-1000000, eal_pft_rt1=-14.29, tdt_sby_bse_xcg_rt=1343.9)],
)


def overseas_view(broker, account):
    """미국주식 잔고(원화 환산). (요약, 보유종목) 반환. 금액 필드는 krw_*·원화 기준 필드를 씁니다."""
    fields = {"act_no": account, "qut_iqr_dit_cd": "1", "fc_sec_trd_nat_cd": "200",
              "cur_cd": "KRW", "xns_dit_cd": "0"}
    holdings, seen, headers, summary = [], set(), {}, None
    for _ in range(30):
        time.sleep(0.3)
        result, response_headers = post(broker.base + OVERSEAS_API, data={"Input_0": fields},
                                        token=broker.auth(), headers=headers, include_headers=True)
        page = result.get("Output_0")
        code = str(result.get("rsp_cd") or "")
        message = str(result.get("rsp_msg") or "").replace(account, "****")
        if not isinstance(page, dict):
            raise RuntimeError(f"나무 해외 조회 응답 ({code}) {message}".strip())
        summary = summary or page
        rows = result.get("Output_1") or []
        if not all(isinstance(row, dict) for row in rows):
            raise RuntimeError(f"나무 해외 조회 응답 형식 오류 ({code})")
        holdings.extend(rows)
        if response_headers.get("cts_flag", "").upper() != "Y":
            return summary, holdings
        cursor = response_headers.get("cts", "")
        if not cursor or cursor in seen:
            break
        seen.add(cursor)
        headers = {"cts": cursor, "cts_flag": "Y"}
    raise RuntimeError("나무 해외 연속조회가 끝나지 않았습니다.")


_QUOTES = {}   # (구분, 종목) -> (만료 시각, 값). 같은 시세를 짧게 재사용해 로딩을 줄입니다.


def _cached(key, fn, ttl=60):
    hit = _QUOTES.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    value = fn()
    _QUOTES[key] = (time.time() + ttl, value)
    return value


def kr_prev_close(live, code):
    """국내 종목의 전일 종가."""
    result = live.call("/krstock/quote/v1/currentPrice", {"iem_cd": code, "market_cd": "KRX"})
    time.sleep(0.3)
    prev = float((result.get("Output_0") or {}).get("stck_prdy_clpr") or 0)
    if prev <= 0:
        raise RuntimeError("전일 종가 없음")
    return prev


def us_closes_desc(live, symbol):
    """미국 종목의 최근 정규장 종가(최신순)."""
    result = live.call("/gbstock/quote/v1/period", {
        "iem_cd": symbol, "end_dt": trader.et_now().strftime("%Y%m%d"), "count": "5", "maxavg": "5",
        "gubun": "3", "xtick": "0001", "today_cls": "0", "market_cls": "1"})
    time.sleep(0.3)
    bars = sorted(result.get("Output_1") or [], key=lambda b: str(b.get("trade_date")), reverse=True)
    closes = [float(b.get("close_prc") or 0) for b in bars if float(b.get("close_prc") or 0) > 0]
    if len(closes) < 2:
        raise RuntimeError("일봉 부족")
    return closes


def today_label(bought, qty):
    return ("당일매수" if bought >= qty else f"당일매수 {bought:g}주") if bought else ""


def day_changes(domestic, overseas, account_key=None):
    """보유 종목별 전일 대비(평가금액 증감, 등락률)와 합계. 미국은 환율 변동을 제외한 주가 변동분입니다.
    오늘 산 수량은 어제 보유하지 않았으므로 전일대비 0으로 계산하고(금액·기준금액 모두 제외) "당일매수"로 표시합니다.
    미국은 응답의 당일 매수 체결 수량, 국내는 날짜별 보유 수량 기록(snapshots.previous_qtys)에서 늘어난 만큼을 오늘 매수분으로 봅니다."""
    live = Namuh("live")
    rows, parts = {}, {"kr": [0.0, 0.0], "us": [0.0, 0.0]}   # [증감 합계, 전일 평가금액 합계]
    before = snapshots.previous_qtys(account_key) if account_key else None
    held_now = {}
    for row in (domestic[1] if domestic else []):
        code = row.get("iem_cd")
        try:
            prev = _cached(("kr", code), lambda: kr_prev_close(live, code))
            qty, now = float(row.get("itg_bnc_qty") or 0), float(row.get("now_pr") or 0)
            held_now[f"kr:{code}"] = qty
            bought = min(max(qty - float(before.get(f"kr:{code}", 0)), 0.0), qty) if before is not None else 0.0
            held = qty - bought
            base_value = prev * held
            gain = (now - prev) * held
            rows[("kr", code)] = dict(amount=gain, pct=(gain / base_value * 100) if base_value else 0.0,
                                      base=base_value, bought=bought,
                                      per=(now - prev) if held else 0.0, today=today_label(bought, qty))
            parts["kr"][0] += gain
            parts["kr"][1] += base_value
        except (RuntimeError, ValueError, TypeError, ZeroDivisionError):
            continue
    for row in (overseas[1] if overseas else []):
        symbol = row.get("iem_cd")
        try:
            closes = _cached(("us", symbol), lambda: us_closes_desc(live, symbol))
            qty, fx = float(row.get("cns_bse_bnc_qty") or 0), float(row.get("tdt_sby_bse_xcg_rt") or 0)
            now = float(row.get("fc_sec_end_pr") or closes[0])
            prev = closes[1] if abs(closes[0] - now) / now < 0.002 else closes[0]
            # 오늘 매수 체결분은 어제 보유하지 않았으므로 전일종가 대신 매입단가를 기준으로 합니다.
            held_now[f"us:{symbol}"] = qty
            bought = min(max(float(row.get("byn_cns_qty") or 0), 0.0), qty)
            held = qty - bought
            base_value = prev * held          # 달러 기준 기준금액(당일 매수분 제외)
            gain = (now - prev) * held
            rows[("us", symbol)] = dict(amount=gain * fx, pct=(gain / base_value * 100) if base_value else 0.0,
                                        base=base_value * fx, bought=bought, per=(now - prev) if held else 0.0,
                                        today=today_label(bought, qty))
            parts["us"][0] += gain * fx
            parts["us"][1] += base_value * fx
        except (RuntimeError, ValueError, TypeError, ZeroDivisionError):
            continue
    if account_key and domestic and overseas:   # 둘 다 조회된 경우에만 기록(한쪽 실패 시 수량이 빠진 기록 방지)
        try:
            snapshots.record_holdings(account_key, held_now)
        except OSError:
            pass
    total, prev_value = parts["kr"][0] + parts["us"][0], parts["kr"][1] + parts["us"][1]
    return dict(rows=rows, kr=parts["kr"], us=parts["us"],
                total=[total, prev_value])


def account_view(broker):
    """국내+미국 현황. 한쪽이 실패해도 다른 쪽은 보여줍니다."""
    account = check_account(post, LIVE, broker.auth(), broker.account_key)
    view = {"domestic": None, "domestic_error": None, "overseas": None, "overseas_error": None,
            "changes": None, "prev_total": None}
    try:
        view["domestic"] = balance_view(broker)
    except RuntimeError as exc:
        view["domestic_error"] = str(exc)
    try:
        view["overseas"] = overseas_view(broker, account)
    except RuntimeError as exc:
        view["overseas_error"] = str(exc)
    try:
        view["changes"] = day_changes(view["domestic"], view["overseas"], broker.account_key)
    except (RuntimeError, ValueError, OSError):
        view["changes"] = None
    if view["domestic"] and view["overseas"]:   # 총자산 일별 기록과 전일 기록
        try:
            dom = float(view["domestic"][0].get("tot_aet_amt") or 0)
            ovs = float(view["overseas"][0].get("eal_amt_sum") or 0)
            snapshots.record(broker.account_key, dom + ovs, dom, ovs)
            view["prev_total"] = snapshots.previous(broker.account_key)
        except (OSError, ValueError):
            pass
    return view


ALL_ACCOUNT_LABEL = "전체계좌 (주계좌 + 퀀트투자용)"
DEFAULT_BALANCE_ACCOUNT = "all"
ALL_ACCOUNT_KEYS = ("1", "2")


def all_accounts_view(brokers):
    """계좌별 전일 대비를 계산한 뒤 금액과 보유 수량을 합산합니다."""
    accounts = []
    for key in ALL_ACCOUNT_KEYS:
        try:
            accounts.append(account_view(brokers[key]))
        except RuntimeError as exc:
            accounts.append({"domestic_error": str(exc), "overseas_error": str(exc)})

    result = {"changes": {"rows": {}, "total": [0.0, 0.0]}}
    markets = (
        ("domestic", "kr", ("tot_aet_amt", "tot_eal_pls", "tot_byn_amt", "dca",
                            "nxt_dd_dca", "nxt2_dd_dca", "drn_pbl_amt", "nas_amt"),
         ("itg_bnc_qty", "eal_amt", "eal_pls_amt", "pft_rt")),
        ("overseas", "us", ("tot_aet_amt", "eal_amt_sum", "eal_pls_sum_amt", "abk_amt", "krw_dca"),
         ("cns_bse_bnc_qty", "krw_eal_amt", "krw_eal_pls_amt", "eal_pft_rt1")),
    )
    for section_name, market, summary_fields, holding_fields in markets:
        error_key = f"{section_name}_error"
        result[section_name] = None
        errors = [f"{ACCOUNTS[key]['label']}: {view.get(error_key) or '조회 결과 없음'}"
                  for key, view in zip(ALL_ACCOUNT_KEYS, accounts) if not view.get(section_name)]
        result[error_key] = " / ".join(errors) if errors else None
        if errors:
            continue

        qty, value, pnl, rate = holding_fields
        balances = [view[section_name] for view in accounts]
        summary = {}
        for field in summary_fields:
            values = [balance.get(field) for balance, _ in balances]
            summary[field] = sum(float(item) for item in values) if all(
                item not in (None, "") for item in values) else None
        holdings, changes = {}, {}
        for view, (_, rows) in zip(accounts, balances):
            daily = (view.get("changes") or {}).get("rows", {})
            for row in rows:
                code = row["iem_cd"]
                if code not in holdings:
                    holdings[code] = {**row, qty: 0.0, value: 0.0, pnl: 0.0}
                for field in (qty, value, pnl):
                    holdings[code][field] += float(row.get(field) or 0)
                changes.setdefault(code, []).append(daily.get((market, code)))
        for code, row in holdings.items():
            cost = row[value] - row[pnl]
            row[rate] = row[pnl] / cost * 100 if cost else None
            daily = changes[code]
            if all(daily):
                amount = sum(change["amount"] for change in daily)
                base = sum(change["base"] for change in daily)
                bought = sum(change["bought"] for change in daily)
                result["changes"]["rows"][(market, code)] = dict(
                    amount=amount, pct=amount / base * 100 if base else 0.0,
                    today=today_label(bought, row[qty]))
        result[section_name] = summary, list(holdings.values())
        if all(view.get("changes") for view in accounts):
            for index in (0, 1):
                result["changes"]["total"][index] += sum(view["changes"][market][index] for view in accounts)
    return result


STYLE = """:root {color-scheme:light; --bg:#f2f6f3; --surface:#fff; --surface2:#f6f9f7; --card:#f9fbfa; --ink:#142420; --muted:#50665d; --line:#dce6e0; --accent:#11614a; --accent-hover:#084b37; --on-accent:#fff; --input-line:#acbdb3; --head:#132e26; --head-ink:#fff; --env-ink:#d9efe4; --env-line:#618074; --hover:#eef6f2; --row-hover:#f6faf7; --chip:#eef2ef; --ok-ink:#11614a; --ok-bg:#e6f4ee; --fail-ink:#8a3035; --fail-bg:#fcecee; --buy-ink:#9b3037; --buy-bg:#fcecee; --sell-ink:#234a99; --sell-bg:#edf2fd; --up:#c0262d; --down:#1f4fb0; --notice:#8a3035; --d-line:#6f8a7f; --d-n-fill:#f6f9f7; --d-n-stroke:#9db3a8; --focus:#196fbe; --z1:#9b3037; --z2:#8aa196; --z3:#234a99}
html[data-theme="dark"] {color-scheme:dark; --bg:#0d1713; --surface:#14211c; --surface2:#1a2b25; --card:#182720; --ink:#e4efe9; --muted:#9db3a8; --line:#2a3f37; --accent:#2f9f7a; --accent-hover:#3ab88e; --on-accent:#06130e; --input-line:#3f574d; --head:#08110e; --head-ink:#e4efe9; --env-ink:#bfe3d3; --env-line:#3f5b50; --hover:#1d332b; --row-hover:#1a2b25; --chip:#223730; --ok-ink:#6fe0b3; --ok-bg:#12332a; --fail-ink:#ff9aa2; --fail-bg:#3b2025; --buy-ink:#ff9aa2; --buy-bg:#3b2025; --sell-ink:#9bbcff; --sell-bg:#1b2742; --up:#ff7b83; --down:#7fa8ff; --notice:#ff9aa2; --d-line:#7f9a8e; --d-n-fill:#1a2b25; --d-n-stroke:#4d665b; --focus:#6aa8ff; --z1:#b83d47; --z2:#5d7469; --z3:#3a62c4}
* {box-sizing:border-box}
body {margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 "Malgun Gothic",system-ui,sans-serif}
header {background:var(--head);color:var(--head-ink)}
.top,main {max-width:1240px;margin:auto;padding-inline:clamp(18px,5vw,56px)}
.top {min-height:64px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.right {display:flex;align-items:center;gap:10px;flex-wrap:wrap;justify-content:flex-end}
.brand {font-size:19px;font-weight:800;letter-spacing:-.02em}
.env {font-size:13px;color:var(--env-ink);border:1px solid var(--env-line);border-radius:40px;padding:4px 12px}
.theme {font-size:13px;color:var(--env-ink);border:1px solid var(--env-line);border-radius:40px;padding:4px 12px;text-decoration:none;white-space:nowrap}
.theme:hover {background:rgba(255,255,255,.1)}
main {padding-top:46px;padding-bottom:64px}
h1 {margin:0;font-size:clamp(30px,5vw,46px);letter-spacing:-.07em;line-height:1.15}
.subtitle {margin:11px 0 28px;color:var(--muted)}
form,section {background:var(--surface);border:1px solid var(--line);border-radius:14px}
form {display:flex;flex-wrap:wrap;align-items:end;gap:16px;padding:20px;margin-bottom:22px}
label {display:grid;gap:6px;color:var(--muted);font-size:13px;font-weight:700}
input,select,button {font:inherit;min-height:44px;border-radius:7px;padding:8px 12px}
input,select {background:var(--surface);border:1px solid var(--input-line);color:var(--ink);min-width:132px}
button {background:var(--accent);border:1px solid var(--accent);color:var(--on-accent);font-weight:700;min-width:100px;cursor:pointer}
button:hover {background:var(--accent-hover)}
.btn {display:inline-flex;align-items:center;justify-content:center;min-height:44px;border-radius:7px;padding:8px 14px;border:1px solid var(--accent);color:var(--accent);background:var(--surface);font-weight:700;text-decoration:none}
.btn:hover {background:var(--hover)}
.tag {display:inline-block;border-radius:20px;padding:2px 9px;font-size:12px;font-weight:700;background:var(--chip)}
.ok {color:var(--ok-ink);background:var(--ok-bg)} .fail {color:var(--fail-ink);background:var(--fail-bg)}
:focus-visible {outline:3px solid var(--focus);outline-offset:3px}
.result-title {padding:16px 20px;display:flex;align-items:center;gap:10px}
h2 {font-size:17px;margin:0} .count {color:var(--muted);font-size:13px}
.table-wrap {overflow:auto}
table {border-collapse:collapse;width:100%;min-width:810px}
th,td {padding:13px 15px;border-top:1px solid var(--line);text-align:left;vertical-align:middle;white-space:nowrap}
th {color:var(--muted);background:var(--surface2);font-size:12px}
th.numeric, .numeric {text-align:right;font-variant-numeric:tabular-nums}
tbody tr:hover {background:var(--row-hover)}
small {display:block;color:var(--muted);font-size:12px}
small:empty {display:none}
.side {display:inline-block;background:var(--chip);padding:3px 9px;border-radius:20px;font-size:12px;font-weight:700}
.buy {color:var(--buy-ink);background:var(--buy-bg)} .sell {color:var(--sell-ink);background:var(--sell-bg)}
.cards {display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;padding:0 20px 20px}
.card {border:1px solid var(--line);border-radius:10px;padding:12px 14px;background:var(--card)}
.card span {display:block;color:var(--muted);font-size:12px;font-weight:700}
.card strong {display:block;font-size:20px;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.section-note {padding:0 20px 14px;color:var(--muted);font-size:12px}
section + section {margin-top:22px}
.rules h2 {margin:0 0 4px}
.panel .cards {padding:0}
.panel {background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:20px;margin-bottom:22px}
.panel > p {margin:0 0 14px;color:var(--muted)}
.diagram {overflow-x:auto}
.diagram svg {display:block;min-width:760px;width:100%;height:auto}
.diagram text {font-family:"Malgun Gothic",system-ui,sans-serif;fill:var(--ink)}
.diagram .t {font-size:15px;font-weight:700} .diagram .s {font-size:12.5px;fill:var(--muted)}
.diagram .lbl {font-size:13px;font-weight:800}
.diagram .line {stroke:var(--d-line);stroke-width:2;fill:none} .diagram .head {fill:var(--d-line)}
.diagram .n-box {fill:var(--d-n-fill);stroke:var(--d-n-stroke);stroke-width:1.5}
.diagram .b-box {fill:var(--buy-bg);stroke:var(--buy-ink);stroke-width:1.8} .diagram .b-txt {fill:var(--buy-ink)}
.diagram .s-box {fill:var(--sell-bg);stroke:var(--sell-ink);stroke-width:1.8} .diagram .s-txt {fill:var(--sell-ink)}
.diagram .sig-box {fill:var(--ok-bg);stroke:var(--ok-ink);stroke-width:2}
.bar {display:flex;height:34px;border-radius:8px;overflow:hidden;font-size:13px;font-weight:700;color:#fff}
.bar span {display:flex;align-items:center;justify-content:center;flex-basis:0}
.bar .z1 {background:var(--z1)} .bar .z2 {background:var(--z2)} .bar .z3 {background:var(--z3)}
.barwrap {position:relative;padding-top:26px}
.marker {position:absolute;top:0;transform:translateX(-50%);text-align:center;font-size:12px;font-weight:800;color:var(--ink);white-space:nowrap}
.marker b {display:block;margin-bottom:20px} .marker i {position:absolute;left:50%;top:18px;width:2px;height:36px;background:var(--ink);transform:translateX(-50%)}
.scale {position:relative;height:20px;font-size:12px;color:var(--muted);margin-top:4px}
.scale span {position:absolute;transform:translateX(-50%)}
.scale span:first-child {transform:none} .scale span:last-child {transform:translateX(-100%)}
.grid2 {display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px}
.item {border:1px solid var(--line);border-radius:10px;padding:12px 14px;background:var(--card)}
.item strong {display:block;margin-bottom:2px} .item span {color:var(--muted);font-size:13px}
.kv {display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}
.kv div {border:1px solid var(--line);border-radius:10px;padding:10px 14px}
.kv small {display:block;color:var(--muted)} .kv b {font-size:17px}
.up {color:var(--up)} .down {color:var(--down)}
.empty,.notice {border-top:1px solid var(--line);padding:36px 20px;text-align:center;color:var(--muted)}
.notice {color:var(--notice);overflow-wrap:anywhere} .notice p {margin:6px 0 0}
.hero {background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:20px;margin-bottom:18px}
.hero-label {display:block;color:var(--muted);font-size:13px;font-weight:700}
.hero-total {display:block;font-size:32px;letter-spacing:-.03em;font-variant-numeric:tabular-nums;margin:2px 0 14px}
.hero-stats {display:grid;grid-template-columns:1fr 1fr;gap:12px}
.hero-stats div {background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.hero-stats span {display:block;color:var(--muted);font-size:12px;font-weight:700}
.hero-stats strong {display:block;font-size:15px;font-variant-numeric:tabular-nums;word-break:keep-all}
.asset-trend svg {display:block;width:100%;height:128px;margin:12px 0;color:var(--accent);overflow:visible}
.asset-trend .axis {display:flex;justify-content:space-between;gap:8px;color:var(--muted);font-size:13px}
.asset-trend .axis span:last-child {text-align:right}
.group {background:var(--surface);border:1px solid var(--line);border-radius:14px;overflow:hidden;margin-bottom:18px}
.holds {list-style:none;margin:0;padding:0}
.hold {display:grid;grid-template-columns:1fr auto;gap:2px 12px;padding:12px 18px;border-top:1px solid var(--line)}
.h-name strong {display:block;font-size:15px}
.h-pl {text-align:right;font-variant-numeric:tabular-nums}
.h-pl strong {display:block;font-size:15px}
.h-chg {grid-column:1 / -1;font-size:12px;font-variant-numeric:tabular-nums}
.more {background:var(--surface);border:1px solid var(--line);border-radius:14px;margin-bottom:18px}
.more summary {cursor:pointer;padding:14px 18px;font-weight:700;color:var(--muted)}
.more .cards {grid-template-columns:repeat(2,1fr);padding:0 14px 14px}
.more .card strong {font-size:16px}
@media(max-width:520px) {main {padding-top:30px} form {gap:10px} label {flex:1} button {width:100%}}"""


THEME_COOKIE = "stockauto_theme"
THEMES = ("dark", "light")
VIEW = {"theme": "dark", "path": "/", "query": []}   # 요청 처리 중인 화면 정보(서버는 한 번에 한 요청만 처리)


def theme_link():
    """현재 화면에서 반대 테마로 바꾸는 링크."""
    other = "light" if VIEW["theme"] == "dark" else "dark"
    query = urlencode([(k, v) for k, v in VIEW["query"] if k != "theme"] + [("theme", other)])
    label = "☀ 라이트 모드" if other == "light" else "☾ 다크 모드"
    return f'<a class="theme" href="{e(VIEW["path"])}?{e(query)}">{label}</a>'


def pwa_head():
    color = "#08110e" if VIEW["theme"] == "dark" else "#132e26"
    return ('<link rel="manifest" href="/stockauto/manifest.webmanifest">'
            f'<meta name="theme-color" content="{color}">'
            '<meta name="mobile-web-app-capable" content="yes">'
            '<meta name="apple-mobile-web-app-capable" content="yes">'
            '<meta name="apple-mobile-web-app-title" content="stockAuto">'
            '<meta name="apple-mobile-web-app-status-bar-style" content="black">'
            '<link rel="apple-touch-icon" href="/stockauto/icons/apple-touch-icon.png">'
            '<link rel="icon" type="image/png" href="/stockauto/icons/icon-192.png">'
            '<script src="/stockauto/pwa.js" defer></script>')


def logout_link():
    return f'<a class="theme" href="{LOGOUT_PATH}">로그아웃</a>' if webauth.password_mode() else ""


def safe_next(value):
    """로그인 후 돌아갈 주소. 이 앱의 화면만 허용합니다(열린 리다이렉트 방지)."""
    ok = value.startswith("/stockauto/") and "//" not in value and "\\" not in value
    return value if ok and not value.startswith((LOGIN_PATH, LOGOUT_PATH)) else BALANCE_PATH


def render_denied(login):
    shown = "확인할 수 없음"
    if login and "@" in login:
        name, _, domain = login.partition("@")
        shown = f"{name[:2]}***@{domain}"
    elif login:
        shown = login
    return f"""<!doctype html>
<html lang="ko" data-theme="{VIEW['theme']}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">{pwa_head()}
<title>접근 권한 없음 | stockAuto</title>
<style>
{STYLE}
</style></head>
<body>
<header><div class="top"><span class="brand">stockAuto</span><span class="right"><span class="env">접근 제한</span>{theme_link()}</span></div></header>
<main><h1>접근 권한이 없습니다</h1>
<p class="subtitle">이 화면은 허용된 계정으로 Tailscale에 로그인한 기기에서만 볼 수 있습니다.</p>
<section class="panel"><p>확인된 계정: <b>{e(shown)}</b></p>
<p style="margin:0">허용된 구글 계정으로 Tailscale에 로그인했는지 확인하세요.</p></section></main></body></html>"""


def render_login(next_path, error):
    notice = f'<div class="notice" role="alert" style="border:0;padding:0 0 14px;text-align:left">{e(error)}</div>' if error else ""
    return f"""<!doctype html>
<html lang="ko" data-theme="{VIEW['theme']}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">{pwa_head()}
<title>로그인 | stockAuto</title>
<style>
{STYLE}
</style></head>
<body>
<header><div class="top"><span class="brand">stockAuto</span><span class="right"><span class="env">로그인</span>{theme_link()}</span></div></header>
<main><h1>로그인</h1><p class="subtitle">계좌 정보를 보려면 비밀번호를 입력하세요.</p>
<form method="post" action="{LOGIN_PATH}" style="max-width:420px;flex-direction:column;align-items:stretch">
{notice}<input type="hidden" name="next" value="{e(next_path)}">
<label>비밀번호<input name="password" type="password" autocomplete="current-password" autofocus required></label>
<button type="submit">로그인</button></form></main></body></html>"""


def e(value):
    return escape(str(value if value is not None else ""), quote=True)


def number(value):
    if value is None or value == "":
        return "—"
    if isinstance(value, (int, float)):
        return f"{value:,}"
    return e(value)


def won(value, unit="원"):
    try:
        return f"{int(float(value)):,}{unit}"
    except (TypeError, ValueError):
        return "—"


def pct(value):
    try:
        return f"{float(value):+.2f}%"
    except (TypeError, ValueError):
        return "—"


def tone(value):
    try:
        return "up" if float(value) > 0 else "down" if float(value) < 0 else ""
    except (TypeError, ValueError):
        return ""


def signed_won(value, unit="원"):
    try:
        return f"{int(round(float(value))):+,}{unit}"
    except (TypeError, ValueError):
        return "—"


def change_text(amount, base):
    """+12,345원 (+1.00%)"""
    try:
        ratio = f" ({amount / base * 100:+.2f}%)" if base else ""
        return f"{signed_won(amount)}{ratio}", tone(amount)
    except (TypeError, ValueError):
        return "—", ""


def qty_text(value):
    try:
        return f"{int(float(value)):,}"
    except (TypeError, ValueError):
        return "—"


def hold_item(name, code, qty, value, pnl, rate, change=None):
    """보유 종목 한 줄: 왼쪽 종목·수량·평가금액, 오른쪽 평가손익·수익률, 아래 전일 대비."""
    chg = ""
    if change:
        today = f' · {e(change["today"])}' if change.get("today") else ""
        chg = (f'<div class="h-chg {tone(change["amount"])}">전일 대비 {signed_won(change["amount"])} '
               f'({pct(change["pct"])}){today}</div>')
    return (f'<li class="hold"><div class="h-name"><strong>{e(name) or "—"}</strong>'
            f'<small>{e(code)} · {qty_text(qty)}주 · 평가 {won(value)}</small></div>'
            f'<div class="h-pl"><strong class="{tone(pnl)}">{signed_won(pnl)}</strong>'
            f'<small class="{tone(pnl)}">{pct(rate)}</small></div>{chg}</li>')


def hold_group(title, items_html):
    return (f'<section class="group"><div class="result-title"><h2>{title}</h2></div>'
            f'<ul class="holds">{items_html}</ul></section>')


def usd(value):
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return "—"


def card_grid(items):
    return '<div class="cards">' + "".join(
        f'<div class="card"><span>{label}</span><strong class="{css}">{value}</strong></div>'
        for label, value, css in items) + "</div>"


def section(title, count, body):
    return (f'<section><div class="result-title"><h2>{title}</h2>'
            f'<span class="count">{count}</span></div>{body}</section>')


def error_box(message):
    return f'<div class="notice" role="alert"><strong>조회할 수 없습니다</strong><p>{e(message)}</p></div>'


def balance_data(mode, brokers, acct):
    if mode == "demo":
        return {"domestic": EXAMPLE_BALANCE, "overseas": EXAMPLE_OVERSEAS}
    view = all_accounts_view(brokers) if acct == "all" else account_view(brokers[acct])
    try:
        view["trend"] = snapshots.asset_trend(ALL_ACCOUNT_KEYS if acct == "all" else (acct,))
    except OSError:
        view["trend"] = None
    return view


def render_trend(trend):
    points = trend["points"]
    change, css = change_text(trend["last"] - trend["first"], trend["first"])
    if len(points) == 1:
        graph = f'<p>{trend["start"]} · {won(trend["first"])}</p>'
    else:
        coords = " ".join(f"{x},{y}" for x, y in points)
        graph = (f'<strong class="{css}">{change}</strong>'
                 f'<svg viewBox="0 0 600 120" preserveAspectRatio="none" role="img" '
                 f'aria-label="총자산 최저 {won(trend["low"])} 최대 {won(trend["high"])}">'
                 f'<polyline points="{coords}" fill="none" stroke="currentColor" '
                 'stroke-width="2.5" vector-effect="non-scaling-stroke" stroke-linejoin="round"/></svg>'
                 f'<div class="axis"><span>{trend["start"]}<br>{won(trend["first"])}</span>'
                 f'<span>{trend["end"]}<br>{won(trend["last"])}</span></div>')
    return (f'<section class="hero asset-trend"><h2>총자산 추이 · 최근 1년</h2>'
            f'<span class="hero-label">기록 {len(points)}일 · 입출금 포함</span>{graph}</section>')


def render(mode, view, error, acct=DEFAULT_BALANCE_ACCOUNT):
    acct_options = "".join(
        f'<option value="{key}" {"selected" if key == acct else ""}>{e(info["label"])}</option>'
        for key, info in ACCOUNTS.items())
    acct_options += f'<option value="all" {"selected" if acct == "all" else ""}>{e(ALL_ACCOUNT_LABEL)}</option>'
    environment = ("예시 데이터" if mode == "demo" else
                   f"{ALL_ACCOUNT_LABEL} · 실계좌" if acct == "all" else
                   f'{ACCOUNTS[acct]["label"]} · {"모의계좌" if ACCOUNTS[acct]["mode"] == "mock" else "실계좌"}')
    if error:
        sections = section("조회 결과", "", error_box(error))
    else:
        parts = []
        domestic, overseas = view["domestic"], view["overseas"]
        changes = view.get("changes")
        rows_change = changes["rows"] if changes else {}
        dom_sum = domestic[0] if domestic else {}
        ovs_sum = overseas[0] if overseas else {}
        # 통합(원화): 국내 총자산은 외화 예수금(원화환산)을 이미 포함하므로 미국 주식 평가금액만 더합니다.
        if domestic and overseas:
            total = float(dom_sum.get("tot_aet_amt") or 0) + float(ovs_sum.get("eal_amt_sum") or 0)
        elif acct == "all":
            total = None
        elif domestic:
            total = float(dom_sum.get("tot_aet_amt") or 0)
        elif overseas:
            total = float(ovs_sum.get("tot_aet_amt") or ovs_sum.get("eal_amt_sum") or 0)
        else:
            total = None
        if total is not None:
            pnl = (float(dom_sum.get("tot_eal_pls") or 0) if domestic else 0.0) \
                + (float(ovs_sum.get("eal_pls_sum_amt") or 0) if overseas else 0.0)
            cost = (float(dom_sum.get("tot_byn_amt") or 0) if domestic else 0.0) \
                + (float(ovs_sum.get("abk_amt") or 0) if overseas else 0.0)
            pnl_text, pnl_css = change_text(pnl, cost)
            day_text, day_css = ("—", "")
            if changes and changes["total"][1]:
                day_text, day_css = change_text(changes["total"][0], changes["total"][1])
            parts.append(
                f'<section class="hero"><span class="hero-label">총자산</span>'
                f'<strong class="hero-total">{won(total)}</strong><div class="hero-stats">'
                f'<div><span>평가손익</span><strong class="{pnl_css}">{pnl_text}</strong></div>'
                f'<div><span>전일 대비</span><strong class="{day_css}">{day_text}</strong></div></div></section>')
        if view.get("trend"):
            parts.append(render_trend(view["trend"]))
        if domestic and domestic[1]:
            parts.append(hold_group(f'국내주식 <span class="count">{len(domestic[1])}종목</span>', "".join(
                hold_item(r.get("iem_nm"), r.get("iem_cd"), r.get("itg_bnc_qty"), r.get("eal_amt"),
                          r.get("eal_pls_amt"), r.get("pft_rt"), rows_change.get(("kr", r.get("iem_cd"))))
                for r in domestic[1])))
        elif not domestic:
            parts.append(section("국내주식", "", error_box(view["domestic_error"])))
        if overseas and overseas[1]:
            parts.append(hold_group(f'미국주식 <span class="count">{len(overseas[1])}종목</span>', "".join(
                hold_item(r.get("iem_nm"), r.get("iem_cd"), r.get("cns_bse_bnc_qty"), r.get("krw_eal_amt"),
                          r.get("krw_eal_pls_amt"), r.get("eal_pft_rt1"), rows_change.get(("us", r.get("iem_cd"))))
                for r in overseas[1])))
        elif not overseas:
            parts.append(section("미국주식", "", error_box(view["overseas_error"])))
        if not ((domestic and domestic[1]) or (overseas and overseas[1])) and (domestic or overseas):
            parts.append('<div class="empty">보유 중인 종목이 없습니다.</div>')
        # 자세한 수치는 접어 둡니다(스크립트 없이 동작하는 details).
        more = []
        if domestic:
            more += [("국내 총자산", won(dom_sum.get("tot_aet_amt"))), ("예수금", won(dom_sum.get("dca"))),
                     ("D+1 예수금", won(dom_sum.get("nxt_dd_dca"))), ("D+2 예수금", won(dom_sum.get("nxt2_dd_dca"))),
                     ("인출가능금액", won(dom_sum.get("drn_pbl_amt"))), ("순자산", won(dom_sum.get("nas_amt")))]
        if overseas:
            fx = next((r.get("tdt_sby_bse_xcg_rt") for r in overseas[1] if r.get("tdt_sby_bse_xcg_rt")), None)
            more += [("미국 주식 평가금액", won(ovs_sum.get("eal_amt_sum"))),
                     ("외화 예수금 (원화)", won(ovs_sum.get("krw_dca"))),
                     ("적용 환율", f"{float(fx):,.2f}원" if fx else "—")]
        if more:
            parts.append('<details class="more"><summary>자세히 보기</summary>'
                         + card_grid(tuple((label, value, "") for label, value in more))
                         + '<div class="section-note">금액은 원화 기준입니다(미국은 적용 환율로 환산, 수익률에는 환율 변동 포함). '
                           '국내 총자산에는 외화 예수금이 포함되어 있어 총자산에서 중복해 더하지 않았습니다. '
                           '전일 대비는 환율 변동을 제외한 주가 변동분이고, 오늘 산 수량은 0으로 계산합니다.</div></details>')
        sections = "".join(parts)
    return f"""<!doctype html>
<html lang="ko" data-theme="{VIEW['theme']}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">{pwa_head()}
<title>계좌 잔액·현황 | stockAuto</title>
<style>
{STYLE}
</style></head>
<body>
<header><div class="top"><span class="brand">stockAuto</span><span class="right"><span class="env">{environment} · 조회 전용</span>{theme_link()}{logout_link()}</span></div></header>
<main><h1>계좌 잔액·현황</h1><p class="subtitle">국내주식과 미국주식을 원화 기준으로 확인합니다.</p>
<form method="get" action="{BALANCE_PATH}">
<label>계좌<select name="acct">{acct_options}</select></label>
<button type="submit">조회</button>
<a class="btn" href="{JOURNAL_PATH}">주식 매매일지</a>

<a class="btn" href="{RULES_PATH}">매매 원칙</a></form>
{sections}</main></body></html>"""


def signal_status(live):
    """신호 종목(QQQ)의 현재 RSI와 신호 상태. 장이 닫혀 있어도 마지막 시세로 참고값을 계산합니다."""
    signal, symbols = trader.load_watchlist()
    if not symbols:
        raise RuntimeError("watchlist.json에 매매 종목이 없습니다.")
    signal = signal or symbols[0]
    now = trader.et_now()
    quote = trader.us_quote(live, signal)
    closes = trader.us_closes(live, signal, quote["date"], now.strftime("%Y%m%d"))
    return dict(signal=signal, value=trader.rsi(closes + [quote["price"]]),
                price=quote["price"], date=quote["date"], now_et=now,
                now_kst=datetime.now(KST), problem=trader.market_problem(quote, now, False))


def status_panel(status, error):
    state = trader.load_state()
    armed = "고점 기록 중" if state["armed"] else "고점 도달 전"
    pending = "전량 매도 대기" if state["kr_pending"] else "대기 주문 없음"
    items = [("미국 매도 기준", armed, ""), ("국내 매도 상태", pending, "")]
    note = ""
    if error:
        note = f'<p role="alert">시세 조회 실패 · {e(error)}</p>'
    elif status:
        items[:0] = [
            (f'{e(status["signal"])} RSI({trader.RSI_PERIOD})', f'{status["value"]:.1f}', ""),
            (f'{e(status["signal"])} 최근 가격', usd(status["price"]), ""),
        ]
        note = (f'<p>조회 {status["now_kst"]:%m/%d %H:%M} KST · 미국 시세일 {e(status["date"])}'
                f' · {"장외 또는 지연 시세" if status["problem"] else "장중 시세"}</p>'
                '<p>최근 시세로 계산한 참고값입니다. 주문은 시장별 실행 시각에 판단합니다.</p>')
    return (f'<section class="panel"><h2>신호와 매도 대기 현황</h2>{note}{card_grid(items)}'
            f'<a class="btn" href="{RULES_PATH}">새로고침</a></section>')


def market_rules(domestic):
    module = trader_kr if domestic else trader
    names = {"305050": "ACE 코스피", "122630": "KODEX 레버리지", "494310": "KODEX 반도체레버리지"}
    try:
        if domestic:
            signal, symbols = "QQQ", module.load_watchlist()
        else:
            signal, symbols = module.load_watchlist()
            signal = signal or (symbols[0] if symbols else "—")
        weights = trader.load_weights(symbols, module.WATCHLIST)
        total = sum(weights.values())
        rows = []
        for code in symbols:
            label = f"{names[code]} ({code})" if code in names else code
            pct = weights[code] / total
            rows.append(f'<li><span>{e(label)}</span><b>{pct:.0%}</b>'
                        f'<meter min="0" max="1" value="{pct}" aria-label="{e(label)} 매수 비중"></meter></li>')
        allocation = '<ul class="allocation">' + "".join(rows) + '</ul>' if rows else '<p>매수 종목 없음</p>'
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError):
        signal, allocation = "—", '<p role="alert">종목과 비중 설정을 확인하세요.</p>'

    def accounts(keys):
        return " · ".join(ACCOUNTS[k]["label"] for k in keys)

    def window(side):
        return "–".join(f"{h:02d}:{m:02d}" for h, m in module.WINDOWS[side])

    if domestic:
        title, zone = "국내장", "한국시간 KST"
        buy, sell = "15:20", "09:30"
        buyers, sellers = trader_kr.KR_ACCOUNTS, trader_kr.KR_SELL_ACCOUNTS
        basis = f"{signal} 미국장 최근 두 거래일의 종가 RSI 비교"
        order = "원화 예수금 기준 · 매수와 매도 모두 현재가 지정가"
        exit_rule = "미국 매도 신호로 국내 매도가 대기 중이면 다음 국내 거래일에 전량 매도"
    else:
        title, zone = "미국장", "미국 동부시간 ET"
        buy, sell = "15:30", "10:00"
        buyers = sellers = AUTO_ACCOUNTS
        basis = f"{signal} 전일 종가 RSI와 장중 RSI 비교"
        order = (f"달러 예수금 기준 · 매수는 매도 1호가, 매도는 매수 1호가 지정가. "
                 f"호가가 현재가에서 {trader.MAX_SPREAD:.0%} 넘게 벗어나면 현재가 적용")
        exit_rule = f"{signal} 직전 마감 RSI로 판단해 미국 보유분 전량 매도 후 국내 매도 대기 등록"
    details = [
        (f"매수 {buy}", accounts(buyers)), ("매수 판단", basis),
        (f"매도 {sell}", accounts(sellers)), ("매도 판단", exit_rule),
        ("주문 방식", order), ("실행 허용 시간", f"매수 {window('buy')} · 매도 {window('sell')}"),
    ]
    fields = "".join(f"<dt>{e(k)}</dt><dd>{e(v)}</dd>" for k, v in details)
    return (f'<section class="panel"><h2>{title}</h2><p>{zone}</p><strong>매수 예산 배분</strong>'
            f'{allocation}<dl>{fields}</dl></section>')


def render_rules(status=None, status_error=None):
    stages = "".join(f'<div><small>{i}단계 · RSI {t:g} 이하로 하락</small><b>기준 예수금의 {pct:.0%}</b></div>'
                     for i, (t, pct) in enumerate(BUY_STAGES, 1))
    return f"""<!doctype html>
<html lang="ko" data-theme="{VIEW['theme']}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">{pwa_head()}
<title>자동매매 원칙 | stockAuto</title>
<style>
{STYLE}
.markets {{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));gap:16px;margin-bottom:22px}}
.markets .panel {{margin:0;min-width:0}}
.allocation {{list-style:none;padding:0;margin:12px 0 18px}}
.allocation li {{display:grid;grid-template-columns:1fr auto;gap:3px 12px;margin-bottom:10px}}
.allocation meter {{grid-column:1/-1;width:100%;height:12px}}
.markets dl {{margin:0;border-top:1px solid var(--line)}}
.markets dt {{color:var(--muted);font-size:13px;margin-top:12px}}
.markets dd {{margin:2px 0;word-break:keep-all}}
</style></head>
<body>
<header><div class="top"><span class="brand">stockAuto</span><span class="right"><span class="env">자동매매 원칙 · 조회 전용</span>{theme_link()}{logout_link()}</span></div></header>
<main class="rules"><h1>자동매매 원칙</h1><p class="subtitle">미국장과 국내장 모두 일봉 RSI({trader.RSI_PERIOD})를 기준으로 단계별 매수와 전량 매도를 판단합니다.</p>
<form method="get" action="{BALANCE_PATH}" style="margin-bottom:22px">
<a class="btn" href="{BALANCE_PATH}">계좌 잔액·현황</a><a class="btn" href="{JOURNAL_PATH}">주식 매매일지</a>
</form>
<div class="markets">{market_rules(False)}{market_rules(True)}</div>
<section class="panel"><h2>단계별 매수</h2>
<p>직전 RSI가 기준보다 높고 이번 RSI가 기준 이하이면 해당 단계를 실행합니다. 시장과 계좌별로 이미 매수한 단계는 전량 매도 후 초기화될 때까지 건너뜁니다.</p>
<div class="kv">{stages}</div>
<p>첫 매수 때의 예수금을 기준으로 계산합니다. 한 번에 여러 단계를 통과하면 비율을 합산하고, 현재 예수금 안에서 종목별 비중에 따라 정수 단위로 주문합니다.</p></section>
<section class="panel"><h2>전량 매도</h2>
<p>미국 신호 종목의 마감 RSI가 {trader.SELL_ARM:g} 이상이면 고점을 기록합니다. 이후 처음 {trader.SELL_TRIGGER:g} 이하로 내려오면 미국장부터 매도하고 다음 국내장으로 이어집니다.</p>
두 계좌에서 각 시장의 모든 보유 종목을 매도 가능 수량만큼 주문합니다. 현재 매수 목록에서 빠진 종목도 포함합니다.</section>
{status_panel(status, status_error)}
<section class="panel"><h2>주문과 알림</h2><p>각 시장의 거래일과 실행 시간을 확인합니다. 미국장은 서머타임에 따라 한국 기준 실행 시각이 달라집니다.</p>
같은 날 같은 계좌·종목·방향의 중복 주문을 차단합니다. 주문 요청은 자동 재전송하지 않습니다. 결과는 카카오톡과 주식 매매일지에서 확인할 수 있습니다.</section>
</main></body></html>"""


def journal_reason(row):
    value = row.get("rsi")
    if row["side"] == "sell" and row.get("currency") != "USD" and not row.get("signal") and value == 0:
        value = None  # 이전 국내 매도 기록은 RSI 대신 0을 저장했습니다.
    signal = f'{row.get("signal") or ""} RSI'.strip()
    reading = f"{value:.1f}" if value is not None else "기록 없음"
    if row.get("stages"):
        return (f'{signal} {row["previous_rsi"]:.1f} → {reading} · {row["stages"]} 하향 돌파'
                f' · 기준 예수금의 {row["budget_ratio"]:.0%} 배분')
    if row.get("signal_day") and row.get("arm") is not None:
        return (f'{row["signal_day"]} 미국장 판단 · {signal} {reading} · '
                f'{row["arm"]:g} 이상 기록 후 {row["trigger"]:g} 이하로 하락')
    return f"{signal} {reading} · 상세 신호 기록 없음"


NOTE_DB = Path(__file__).with_name("journal_notes.sqlite3")
NOTE_TOKEN = secrets.token_urlsafe(32)
NOTE_LIMIT = 2000


def trade_id(row):
    # 기존 이력도 파일 순서나 조회 조건과 무관하게 같은 주문에 연결합니다.
    data = json.dumps(row, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()


def journal_rows(rows):
    return [r for r in rows if isinstance(r, dict) and r.get("account") in ACCOUNTS
            and r.get("side") in ("buy", "sell") and r.get("time") and r.get("mode") != "mock"]


def read_notes():
    if not NOTE_DB.exists():
        return {}
    with closing(sqlite3.connect(NOTE_DB)) as db:
        return dict(db.execute("SELECT trade_id, note FROM notes"))


def save_note(key, note):
    with closing(sqlite3.connect(NOTE_DB)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS notes (trade_id TEXT PRIMARY KEY, note TEXT NOT NULL)")
        if note:
            db.execute("INSERT OR REPLACE INTO notes VALUES (?, ?)", (key, note))
        else:
            db.execute("DELETE FROM notes WHERE trade_id = ?", (key,))


def journal_url(query):
    fields = {k: query[k][0] for k in ("month", "acct", "market", "side") if query.get(k, [""])[0]}
    return JOURNAL_PATH + ("?" + urlencode(fields) if fields else "")


def note_editor(key, note, action):
    return f"""<div class="opinion">
{f'<div class="memo"><b>내 의견</b><p>{e(note)}</p></div>' if note else ''}
<details><summary>{"의견 수정" if note else "+ 내 의견 작성"}</summary>
<form method="post" action="{e(action)}">
<input type="hidden" name="token" value="{NOTE_TOKEN}">
<input type="hidden" name="trade" value="{key}">
<label>내 의견<textarea name="note" rows="4" maxlength="{NOTE_LIMIT}"
placeholder="매매 판단과 다음에 확인할 점을 남겨보세요.">{e(note)}</textarea></label>
<button type="submit">의견 저장</button><small>최대 {NOTE_LIMIT:,}자 · 내용을 비워 저장하면 삭제됩니다.</small>
</form></details></div>"""


def render_journal(rows, query):
    """주문 이력을 날짜별로 묶습니다. 조회하거나 새로고침할 때 주문 기록을 추가하지 않습니다."""
    rows = journal_rows(rows)
    notes = read_notes()
    action = journal_url(query)
    saved = query.get("saved", [""])[0]
    months = sorted({r["time"][:7] for r in rows}, reverse=True)
    filters = [
        ("month", "기간", {m: m for m in months}, lambda r: r["time"][:7]),
        ("acct", "계좌", {k: v["label"] for k, v in ACCOUNTS.items()}, lambda r: r["account"]),
        ("market", "시장", {"USD": "미국", "KRW": "국내"}, lambda r: r.get("currency", "KRW")),
        ("side", "구분", {"buy": "매수", "sell": "매도"}, lambda r: r["side"]),
    ]
    controls = []
    for key, title, choices, field in filters:
        selected = query.get(key, [""])[0]
        if selected in choices:
            rows = [r for r in rows if field(r) == selected]
        options = "".join(f'<option value="{e(k)}" {"selected" if k == selected else ""}>{e(v)}</option>'
                          for k, v in choices.items())
        controls.append(f'<label>{title}<select name="{key}"><option value="">전체</option>{options}</select></label>')

    days = {}
    counts = {"buy": 0, "sell": 0}
    totals = {"buy": {"KRW": 0, "USD": 0}, "sell": {"KRW": 0, "USD": 0}}
    for row in rows:
        us = row.get("currency") == "USD"
        money = usd if us else won
        side = row["side"]
        amount = row["price"] * row["qty"]
        if row.get("ok"):
            counts[side] += 1
            totals[side]["USD" if us else "KRW"] += amount
        symbol = row.get("symbol", "")
        name = row.get("name") or symbol
        code = f" · {symbol}" if name != symbol else ""
        key = trade_id(row)
        feedback = '<small role="status">의견을 저장했습니다.</small>' if saved == key else ""
        entry = f"""<article class="entry" id="order-{key}">
<div><span class="side {side}">{"매수" if side == "buy" else "매도"}</span>
<strong>{e(name)}{e(code)}</strong></div>
<div class="amount"><strong>{money(amount)}</strong><small>{number(row["qty"])}주 × {money(row["price"])}</small></div>
<small>{e(row["time"][11:])} · {"미국" if us else "국내"} · {e(row.get("label") or ACCOUNTS[row["account"]]["label"])}</small>
<div class="reason">{e(journal_reason(row))}</div>
<details><summary class="tag {"ok" if row.get("ok") else "fail"}">{"주문 접수" if row.get("ok") else "접수 확인 필요"} ▾</summary>
<small>{e(row.get("result"))}</small></details>{note_editor(key, notes.get(key, ""), action)}{feedback}</article>"""
        days.setdefault(row["time"][:10], []).append(entry)
    blocks = "".join(f'<section><div class="result-title"><h2>{e(day)}</h2>'
                     f'<span class="count">{len(days[day])}건</span></div>{"".join(days[day])}</section>'
                     for day in sorted(days, reverse=True))
    if not blocks:
        blocks = '<section class="empty">표시할 주문이 없습니다. 자동매매 주문이 발생하면 여기에 기록됩니다.</section>'
    stats = card_grid([
        (f'{title} 접수 · {counts[side]}건', f'{won(totals[side]["KRW"])} · {usd(totals[side]["USD"])}', "")
        for side, title in (("buy", "매수"), ("sell", "매도"))
    ] + [("접수 확인 필요", f"{len(rows) - sum(counts.values())}건", "")])
    return f"""<!doctype html>
<html lang="ko" data-theme="{VIEW['theme']}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">{pwa_head()}
<title>주식 매매일지 | stockAuto</title><style>{STYLE}
.entry {{display:grid;grid-template-columns:1fr auto;gap:6px 16px;border-top:1px solid var(--line);padding:18px 20px;overflow-wrap:anywhere}}
.entry .amount {{grid-column:2;grid-row:1/3;text-align:right;font-variant-numeric:tabular-nums}}
.entry .reason,.entry details,.opinion,.entry [role=status] {{grid-column:1/-1}}
.entry:target {{scroll-margin-top:20px;box-shadow:inset 3px 0 var(--accent)}}
.opinion summary,.entry [role=status] {{color:var(--accent);font-weight:700;font-size:14px}}
.opinion form {{margin:10px 0 0;padding:12px;align-items:center}}
.opinion label {{flex:1 0 100%;min-width:0}}
.opinion textarea {{width:100%;resize:vertical;font:inherit;font-size:16px;color:var(--ink);background:var(--input);border:1px solid var(--input-line);border-radius:8px;padding:10px}}
.memo {{background:var(--chip);border-radius:10px;padding:12px;margin:6px 0}}
.memo p {{white-space:pre-wrap;margin:4px 0 0}}
.entry .reason {{font-size:14px;margin:4px 0}}
.entry summary {{cursor:pointer;list-style:none}}
.entry details small {{margin-top:6px}}
.journal .cards {{padding:0 0 20px;grid-template-columns:repeat(auto-fit,minmax(min(100%,265px),1fr))}}
.journal .card strong {{overflow-wrap:anywhere}}
@media(max-width:480px) {{.entry {{grid-template-columns:1fr;padding:14px}} .entry .amount {{grid-area:3/1;text-align:left}} .entry .amount small {{display:inline;margin-left:10px}}}}
</style></head><body>
<header><div class="top"><span class="brand">stockAuto</span><span class="right">{theme_link()}{logout_link()}</span></div></header>
<main class="journal"><h1>주식 매매일지</h1>
<p class="subtitle">자동매매 주문을 한국시간 기준으로 기록합니다. 합계는 접수된 주문의 지정가 기준이며 실제 체결 내역은 나무 앱에서 확인하세요.</p>
<form action="{JOURNAL_PATH}" method="get">{"".join(controls)}<button type="submit">조회</button>
<a class="btn" href="{JOURNAL_PATH}">초기화</a><a class="btn" href="{BALANCE_PATH}">잔고</a>
<a class="btn" href="{RULES_PATH}">매매 원칙</a></form>
{stats}{blocks}</main></body></html>"""


MOBILE_ORIGIN = "https://darktemfirex.github.io"
MOBILE_ROOT = "/stockauto/api/v1/"


def mobile_journal():
    notes = read_notes()
    entries = []
    for row in journal_rows(read_trades()):
        key = trade_id(row)
        item = {k: row.get(k) for k in ("time", "account", "side", "name", "symbol", "qty", "price", "ok")}
        item.update(id=key, currency=row.get("currency", "KRW"), reason=journal_reason(row),
                    note=notes.get(key, ""), result=row.get("result") if row.get("ok") else "나무 앱에서 접수 확인 필요")
        entries.append(item)
    return entries


def mobile_rules():
    signal, us = trader.load_watchlist()
    kr = trader_kr.load_watchlist()
    def allocation(symbols, path):
        weights = trader.load_weights(symbols, path)
        return {k: round(v / sum(weights.values()) * 100, 2) for k, v in weights.items()}
    state = trader.load_state()
    return dict(signal=signal or us[0], us=allocation(us, trader.WATCHLIST),
                kr=allocation(kr, trader_kr.WATCHLIST), stages=BUY_STAGES, arm=trader.SELL_ARM,
                trigger=trader.SELL_TRIGGER, armed=state["armed"], pending=state["kr_pending"],
                usAccounts=AUTO_ACCOUNTS, krBuy=trader_kr.KR_ACCOUNTS, krSell=trader_kr.KR_SELL_ACCOUNTS,
                usWindows=trader.WINDOWS, krWindows=trader_kr.WINDOWS)


class SingleServer(HTTPServer):
    allow_reuse_address = False   # Windows에서 같은 포트에 서버가 여러 개 뜨는 것을 막습니다(이미 실행 중이면 바로 종료)


def handler_for(mode, brokers):
    class Dashboard(BaseHTTPRequestHandler):
        timeout = 5

        def host_ok(self):
            host = (self.headers.get("Host") or "").lower()
            if host == f"127.0.0.1:{self.server.server_port}":
                return True
            # 외부(Tailscale 등) 주소는 로그인이 켜져 있고 허용 목록에 있을 때만 받습니다.
            allowed = {h.strip().lower() for h in os.environ.get("STOCKAUTO_ALLOWED_HOSTS", "").split(",") if h.strip()}
            return (webauth.enabled() or webauth.identity_enabled()) and host.split(":")[0] in allowed

        def cookies(self):
            return {k.strip(): v.strip() for k, _, v in (c.partition("=") for c in self.headers.get("Cookie", "").split(";"))}

        def secure(self):
            return (self.headers.get("X-Forwarded-Proto", "").lower() == "https"
                    and self.client_address[0] in ("127.0.0.1", "::1"))

        def redirect(self, location, session=None, clear_session=False):
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            # Lax: 다른 사이트(AX Works 모음 페이지, 메신저 링크 등)에서 눌러 들어올 때도 로그인 쿠키가 전달됩니다.
            # Strict면 그런 이동에서는 쿠키가 빠져 매번 비밀번호를 다시 묻게 됩니다. 의견 저장 시에는 별도로 요청 토큰을 검증합니다.
            flags = "Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if self.secure() else "")
            if session:
                self.send_header("Set-Cookie", f"{webauth.COOKIE}={session}; Max-Age={webauth.SESSION_SECONDS}; {flags}")
            if clear_session:
                self.send_header("Set-Cookie", f"{webauth.COOKIE}=; Max-Age=0; {flags}")
            self.end_headers()

        def send_file(self, name, content_type, cache):
            body = (PWA_DIR / name).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def post_note(self, target):
            who, _ = (webauth.check_identity(self.headers, self.client_address[0])
                      if webauth.identity_enabled() else (None, None))
            if not who and (webauth.identity_enabled() or webauth.enabled()):
                if not webauth.password_mode() or not webauth.valid_token(self.cookies().get(webauth.COOKIE, "")):
                    self.send_error(403)
                    return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if not 0 < length <= 32768:
                self.send_error(413)
                return
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"), keep_blank_values=True)
            if not secrets.compare_digest(form.get("token", [""])[0].encode(), NOTE_TOKEN.encode()):
                self.send_error(403)
                return
            key = form.get("trade", [""])[0]
            note = form.get("note", [""])[0].replace("\r\n", "\n").strip()
            if "note" not in form or len(note) > NOTE_LIMIT:
                self.send_error(400)
                return
            if not any(trade_id(row) == key for row in journal_rows(read_trades())):
                self.send_error(404)
                return
            try:
                save_note(key, note)
            except sqlite3.Error:
                self.send_error(500)
                return
            query = parse_qs(target.query)
            url = journal_url(query)
            self.redirect(url + ("&" if "?" in url else "?") + f"saved={key}#order-{key}")

        def mobile_reply(self, status, data):
            body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Access-Control-Allow-Origin", MOBILE_ORIGIN)
            self.send_header("Vary", "Origin")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            if (not self.host_ok() or self.headers.get("Origin") != MOBILE_ORIGIN
                    or not urlsplit(self.path).path.startswith(MOBILE_ROOT)):
                self.send_error(403)
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", MOBILE_ORIGIN)
            self.send_header("Access-Control-Allow-Methods", "GET, POST")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-StockAuto")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Vary", "Origin")
            self.end_headers()

        def mobile_request(self, target):
            # Only named Tailscale identities. Never accept localhost shortcuts or password cookies here.
            if self.headers.get("Origin") != MOBILE_ORIGIN or self.headers.get("X-StockAuto") != "1":
                self.send_error(403)
                return
            who, _ = webauth.check_identity(self.headers, self.client_address[0])
            if not who or who == "local" or who not in webauth.allowed_emails():
                return self.mobile_reply(403, {"error": "identity"})
            resource = target.path[len(MOBILE_ROOT):]
            try:
                if self.command == "POST":
                    if resource != "note" or self.headers.get("Content-Type") != "application/json":
                        return self.mobile_reply(400, {})
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 32768:
                        return self.mobile_reply(413, {})
                    form = json.loads(self.rfile.read(length).decode())
                    if not isinstance(form, dict):
                        return self.mobile_reply(400, {})
                    key, note = form.get("id"), form.get("note")
                    if not isinstance(note, str) or len(note) > NOTE_LIMIT:
                        return self.mobile_reply(400, {})
                    if not any(trade_id(r) == key for r in journal_rows(read_trades())):
                        return self.mobile_reply(404, {})
                    save_note(key, note.strip())
                    return self.mobile_reply(200, {"note": note.strip()})
                if resource == "info":
                    data = {"accounts": {k: v["label"] for k, v in ACCOUNTS.items()}, "demo": mode == "demo"}
                elif resource == "journal":
                    data = mobile_journal()
                elif resource == "rules":
                    data = mobile_rules()
                elif resource == "signal":
                    current = signal_status(Namuh("live")) if mode != "demo" else None
                    data = {k: current[k] for k in ("signal", "value", "price", "date")} if current else {}
                elif resource == "balance":
                    key = parse_qs(target.query).get("acct", ["all"])[0]
                    if key != "all" and key not in ACCOUNTS:
                        return self.mobile_reply(400, {})
                    data = mobile_api.balance(balance_data(mode, brokers, key))
                else:
                    return self.mobile_reply(404, {})
                self.mobile_reply(200, data)
            except (RuntimeError, ValueError, OSError, sqlite3.Error, KeyError, TypeError, IndexError):
                self.mobile_reply(502, {"error": "unavailable"})

        def do_POST(self):
            if not self.host_ok():
                self.send_error(403)
                return
            target = urlsplit(self.path)
            if target.path.startswith(MOBILE_ROOT):
                return self.mobile_request(target)
            if target.path == JOURNAL_PATH:
                self.post_note(target)
                return
            if target.path != LOGIN_PATH or not webauth.password_mode():
                self.send_error(404)
                return
            if webauth.identity_enabled():   # 혼합 모드: 이미 허용된 Tailscale 기기는 로그인이 필요 없습니다
                who, _ = webauth.check_identity(self.headers, self.client_address[0])
                if who:
                    self.send_error(404)
                    return
            length = int(self.headers.get("Content-Length") or 0)
            if length > 2048:
                self.send_error(413)
                return
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            next_path = safe_next(form.get("next", [""])[0])
            cookies = self.cookies()
            VIEW.update(theme=cookies.get(THEME_COOKIE) if cookies.get(THEME_COOKIE) in THEMES else "dark",
                        path=LOGIN_PATH, query=[])
            wait = webauth.lock_remaining()
            if wait:
                self.respond(429, render_login(next_path, f"로그인 시도가 너무 많습니다. {wait}초 뒤에 다시 시도하세요."))
            elif webauth.check_password(form.get("password", [""])[0]):
                self.redirect(next_path, session=webauth.issue_token())
            else:
                self.respond(401, render_login(next_path, "비밀번호가 맞지 않습니다."))

        def do_GET(self):
            if not self.host_ok():
                self.send_error(403)
                return
            target = urlsplit(self.path)
            if target.path.startswith(MOBILE_ROOT):
                return self.mobile_request(target)
            if target.path in PWA_FILES:
                self.send_file(*PWA_FILES[target.path])
                return
            if target.path not in ("/", "/stockauto/orders", BALANCE_PATH, HISTORY_PATH, JOURNAL_PATH, RULES_PATH, LOGIN_PATH, LOGOUT_PATH):
                self.send_error(404)
                return
            if target.path in ("/", "/stockauto/orders"):  # 이전 주소(즐겨찾기)는 잔액 화면으로
                self.send_response(302)
                self.send_header("Location", BALANCE_PATH)
                self.end_headers()
                return
            query = parse_qs(target.query, keep_blank_values=True)
            requested = query.get("theme", [""])[0]
            if requested in THEMES:   # 테마 전환: 쿠키에 저장하고 같은 화면으로 되돌아갑니다
                rest = urlencode([(k, v) for k, v in parse_qsl(target.query, keep_blank_values=True) if k != "theme"])
                self.send_response(302)
                self.send_header("Location", target.path + ("?" + rest if rest else ""))
                self.send_header("Set-Cookie", f"{THEME_COOKIE}={requested}; Path=/; Max-Age=31536000; SameSite=Strict; HttpOnly")
                self.end_headers()
                return
            cookies = self.cookies()
            VIEW.update(theme=cookies.get(THEME_COOKIE) if cookies.get(THEME_COOKIE) in THEMES else "dark",
                        path=target.path, query=parse_qsl(target.query, keep_blank_values=True))
            who, denied = (webauth.check_identity(self.headers, self.client_address[0])
                           if webauth.identity_enabled() else (None, None))
            if who:
                if target.path in (LOGIN_PATH, LOGOUT_PATH):   # 허용된 기기에는 로그인 화면이 없습니다
                    self.redirect(BALANCE_PATH)
                    return
            elif webauth.identity_enabled() and not webauth.password_mode():
                self.respond(403, render_denied(denied))   # 이메일 모드만 켜져 있으면 비밀번호 경로가 없습니다
                return
            else:
                signed_in = not webauth.enabled() or webauth.valid_token(cookies.get(webauth.COOKIE, ""))
                if target.path == LOGOUT_PATH:
                    self.redirect(LOGIN_PATH if webauth.enabled() else BALANCE_PATH, clear_session=True)
                    return
                if target.path == LOGIN_PATH:
                    if not webauth.enabled() or signed_in:
                        self.redirect(safe_next(query.get("next", [""])[0]))
                    else:
                        self.respond(200, render_login(safe_next(query.get("next", [""])[0]), None))
                    return
                if not signed_in:
                    self.redirect(LOGIN_PATH + "?" + urlencode({"next": self.path}))
                    return
            if target.path == RULES_PATH:
                status, status_error = None, None
                if mode != "demo":
                    try:
                        status = signal_status(Namuh("live"))
                    except (RuntimeError, ValueError, OSError) as exc:
                        status_error = str(exc)
                self.respond(200, render_rules(status, status_error))
                return
            if target.path == JOURNAL_PATH:
                self.respond(200, render_journal(read_trades(), query))
                return
            if target.path == HISTORY_PATH:
                self.redirect(journal_url(query))
                return
            acct = query.get("acct", [DEFAULT_BALANCE_ACCOUNT])[0]
            if acct != "all" and acct not in ACCOUNTS:
                acct = DEFAULT_BALANCE_ACCOUNT
            data, error, http_status = None, None, 200
            try:
                data = balance_data(mode, brokers, acct)
            except RuntimeError as exc:
                error, http_status = str(exc), 502
            self.respond(http_status, render(mode, data, error, acct))

        def respond(self, http_status, html):
            body = html.encode("utf-8")
            self.send_response(http_status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    return Dashboard


def prompt_credentials():
    prompts = (
        ("NHPLUG_APP_KEY", "나무 앱 키"),
        ("NHPLUG_APP_SECRET", "나무 앱 시크릿"),
        ("NHPLUG_ACCOUNT1", "주계좌 번호"),
        ("NHPLUG_ACCOUNT2", "퀀트투자용 계좌 번호"),
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        for key, label in prompts:
            value = getpass(f"{label}: ").strip()
            if not value:
                raise ValueError(f"{label} 값을 입력하세요.")
            os.environ[key] = value


def main():
    parser = argparse.ArgumentParser(description="나무증권 국내주식 계좌 잔액·현황 조회 웹 화면")
    parser.add_argument("--mode", choices=("live", "demo"), default="live",
                        help="live: .env의 3개 계좌 조회, demo: 예시 데이터")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--prompt-credentials", action="store_true",
                        help="실행 창에서 나무 계좌 인증 정보를 입력합니다.")
    args = parser.parse_args()
    if args.prompt_credentials:
        if args.mode == "demo":
            parser.error("예시 모드에서는 인증 정보 입력이 필요하지 않습니다.")
        try:
            prompt_credentials()
        except (GetPassWarning, EOFError):
            parser.exit(1, "입력을 숨길 수 있는 Windows 터미널에서 실행하세요.\n")
        except KeyboardInterrupt:
            parser.exit(1, "\n입력을 취소했습니다.\n")
        except ValueError as exc:
            parser.exit(1, f"{exc}\n")
    brokers = {}
    for key, info in ACCOUNTS.items():
        brokers[key] = Namuh(info["mode"])
        brokers[key].account_key = key
    try:
        with SingleServer(("127.0.0.1", args.port), handler_for(args.mode, brokers)) as server:
            url = f"http://127.0.0.1:{server.server_port}{BALANCE_PATH}"
            print(url, flush=True)
            if args.open:
                Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
