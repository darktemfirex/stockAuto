import argparse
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

from accounts import ACCOUNTS, check_account, read_trades
import snapshots
import trader
import webauth
from stock_auto import LIVE, Namuh, post

KST = timezone(timedelta(hours=9))
BALANCE_PATH = "/stockauto/balance"
HISTORY_PATH = "/stockauto/history"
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
    오늘 산 수량은 어제 보유하지 않았으므로 전일종가 대신 매입단가를 기준으로 합니다.
    국내는 날짜별 보유 수량 기록(snapshots.previous_qtys)에서 늘어난 만큼을 오늘 매수분으로 봅니다."""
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
            buy_price = float(row.get("phs_pr") or 0)
            bought = min(max(qty - float(before.get(f"kr:{code}", 0)), 0.0), qty) if before is not None else 0.0
            if bought and buy_price <= 0:
                bought = 0.0
            held = qty - bought
            base_value = prev * held + buy_price * bought
            gain = (now - prev) * held + (now - buy_price) * bought
            rows[("kr", code)] = dict(amount=gain, pct=(gain / base_value * 100) if base_value else 0.0,
                                      per=gain / qty if qty else 0.0, today=today_label(bought, qty))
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
            buy_price = float(row.get("fc_phs_uit_pr") or 0)
            if bought and buy_price <= 0:
                bought = 0.0
            held = qty - bought
            base_value = prev * held + buy_price * bought          # 달러 기준 기준금액
            gain = (now - prev) * held + (now - buy_price) * bought
            rows[("us", symbol)] = dict(amount=gain * fx, pct=(gain / base_value * 100) if base_value else 0.0,
                                        per=gain / qty if qty else 0.0,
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


def change_cell(change, usd_per=None):
    """전일 대비 칸: 평가금액 증감(원) + 등락률. 계산하지 못했으면 —"""
    if not change:
        return '<td class="numeric">—</td>'
    sub = pct(change["pct"]) + (f" · {usd_per}" if usd_per else "")
    if change.get("today"):
        sub += f" · {change['today']}(매입가 기준)"
    return (f'<td class="numeric {tone(change["amount"])}">{signed_won(change["amount"])}'
            f'<small class="{tone(change["amount"])}">{sub}</small></td>')


def change_text(amount, base):
    """카드용: +12,345원 (+1.00%)"""
    try:
        ratio = f" ({amount / base * 100:+.2f}%)" if base else ""
        return f"{signed_won(amount)}{ratio}", tone(amount)
    except (TypeError, ValueError):
        return "—", ""


def holding_row(row, change=None):
    return (f'<tr><td><strong>{e(row.get("iem_nm")) or "—"}</strong><small>{e(row.get("iem_cd"))}</small></td>'
            f'<td class="numeric">{won(row.get("itg_bnc_qty"), "주")}</td>'
            f'<td class="numeric">{won(row.get("phs_pr"))}</td>'
            f'<td class="numeric">{won(row.get("now_pr"))}</td>'
            f'<td class="numeric">{won(row.get("eal_amt"))}</td>'
            + change_cell(change) +
            f'<td class="numeric {tone(row.get("eal_pls_amt"))}">{won(row.get("eal_pls_amt"))}</td>'
            f'<td class="numeric {tone(row.get("pft_rt"))}">{pct(row.get("pft_rt"))}</td></tr>')


def usd(value):
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return "—"


def card_grid(items):
    return '<div class="cards">' + "".join(
        f'<div class="card"><span>{label}</span><strong class="{css}">{value}</strong></div>'
        for label, value, css in items) + "</div>"


def overseas_row(row, change=None):
    per = f'{change["per"]:+.2f}$' if change else None
    return (f'<tr><td><strong>{e(row.get("iem_nm")) or "—"}</strong>'
            f'<small>{e(row.get("iem_cd"))} · {e(row.get("fc_sec_trd_nat_nm"))}</small></td>'
            f'<td class="numeric">{won(row.get("cns_bse_bnc_qty"), "주")}</td>'
            f'<td class="numeric">{won(row.get("phs_uit_pr"))}<small>{usd(row.get("fc_phs_uit_pr"))}</small></td>'
            f'<td class="numeric">{won(row.get("end_pr"))}<small>{usd(row.get("fc_sec_end_pr"))}</small></td>'
            f'<td class="numeric">{won(row.get("krw_eal_amt"))}</td>'
            + change_cell(change, per) +
            f'<td class="numeric {tone(row.get("krw_eal_pls_amt"))}">{won(row.get("krw_eal_pls_amt"))}</td>'
            f'<td class="numeric {tone(row.get("eal_pft_rt1"))}">{pct(row.get("eal_pft_rt1"))}</td></tr>')


def section(title, count, body):
    return (f'<section><div class="result-title"><h2>{title}</h2>'
            f'<span class="count">{count}</span></div>{body}</section>')


def error_box(message):
    return f'<div class="notice" role="alert"><strong>조회할 수 없습니다</strong><p>{e(message)}</p></div>'


def render(mode, view, error, acct="1"):
    acct_options = "".join(
        f'<option value="{key}" {"selected" if key == acct else ""}>{e(info["label"])}</option>'
        for key, info in ACCOUNTS.items())
    environment = ("예시 데이터" if mode == "demo" else
                   f'{ACCOUNTS[acct]["label"]} · {"모의계좌" if ACCOUNTS[acct]["mode"] == "mock" else "실계좌"}')
    if error:
        sections = section("조회 결과", "", error_box(error))
    else:
        parts = []
        domestic, overseas = view["domestic"], view["overseas"]
        changes = view.get("changes")
        rows_change = changes["rows"] if changes else {}
        # 통합(원화): 국내 총자산은 외화 예수금(원화환산)을 이미 포함하므로 미국 주식 평가금액만 더합니다.
        if domestic and overseas:
            total = float(domestic[0].get("tot_aet_amt") or 0) + float(overseas[0].get("eal_amt_sum") or 0)
            fx = next((r.get("tdt_sby_bse_xcg_rt") for r in overseas[1] if r.get("tdt_sby_bse_xcg_rt")), None)
            cards = [("통합 총자산", won(total), ""),
                     ("국내 총자산", won(domestic[0].get("tot_aet_amt")), ""),
                     ("미국 주식 평가금액", won(overseas[0].get("eal_amt_sum")), ""),
                     ("적용 환율 (USD/KRW)", f"{float(fx):,.2f}원" if fx else "—", "")]
            note = "국내 총자산에는 외화 예수금(원화 환산)이 포함되어 있어 중복해서 더하지 않았습니다."
            if changes and changes["total"][1]:
                text, css = change_text(changes["total"][0], changes["total"][1])
                cards.append(("보유 종목 전일 대비", text, css))
            prev = view.get("prev_total")
            if prev:
                diff = total - float(prev.get("total") or 0)
                text, css = change_text(diff, float(prev.get("total") or 0))
                cards.append((f"총자산 전일 대비 ({prev['date'][5:]} 기록)", text, css))
                note += " 총자산 전일 대비는 입출금도 포함한 값입니다."
            else:
                cards.append(("총자산 전일 대비", "기록 시작", ""))
                note += " 총자산 전일 대비는 오늘부터 기록하며 내일부터 표시됩니다."
            parts.append(section("통합 (원화 환산)", "", card_grid(tuple(cards)) +
                                 f'<div class="section-note">{note}</div>'))
        if domestic:
            summary, holdings = domestic
            items = (("예수금", won(summary.get("dca")), ""),
                     ("D+1 예수금", won(summary.get("nxt_dd_dca")), ""),
                     ("D+2 예수금", won(summary.get("nxt2_dd_dca")), ""),
                     ("인출가능금액", won(summary.get("drn_pbl_amt")), ""),
                     ("총자산", won(summary.get("tot_aet_amt")), ""),
                     ("순자산", won(summary.get("nas_amt")), ""),
                     ("총매수금액", won(summary.get("tot_byn_amt")), ""),
                     ("총평가금액", won(summary.get("tot_eal_amt")), ""),
                     ("총평가손익", won(summary.get("tot_eal_pls")), tone(summary.get("tot_eal_pls"))),
                     ("수익률", pct(summary.get("pft_rt")), tone(summary.get("pft_rt"))))
            if changes and changes["kr"][1]:
                text, css = change_text(changes["kr"][0], changes["kr"][1])
                items += (("보유 종목 전일 대비", text, css),)
            if holdings:
                table = ('<div class="table-wrap" role="region" aria-label="국내 보유 종목" tabindex="0"><table><thead><tr>'
                         '<th scope="col">종목</th><th scope="col" class="numeric">보유 수량</th>'
                         '<th scope="col" class="numeric">매입 단가</th><th scope="col" class="numeric">현재가</th>'
                         '<th scope="col" class="numeric">평가 금액</th><th scope="col" class="numeric">전일 대비</th>'
                         '<th scope="col" class="numeric">평가 손익</th><th scope="col" class="numeric">수익률</th></tr></thead><tbody>'
                         + "".join(holding_row(r, rows_change.get(("kr", r.get("iem_cd")))) for r in holdings)
                         + "</tbody></table></div>")
            else:
                table = '<div class="empty">보유 중인 국내 종목이 없습니다.</div>'
            parts.append(section("국내주식", f"보유 {len(holdings):,}종목", card_grid(items) + table))
        else:
            parts.append(section("국내주식", "", error_box(view["domestic_error"])))
        if overseas:
            summary, rows = overseas
            items = (("평가금액", won(summary.get("eal_amt_sum")), ""),
                     ("매입금액", won(summary.get("abk_amt")), ""),
                     ("평가손익", won(summary.get("eal_pls_sum_amt")), tone(summary.get("eal_pls_sum_amt"))),
                     ("수익률", pct(summary.get("krw_pft_rt")), tone(summary.get("krw_pft_rt"))),
                     ("외화 예수금 (원화 환산)", won(summary.get("krw_dca")), ""),
                     ("총자산", won(summary.get("tot_aet_amt")), ""))
            if changes and changes["us"][1]:
                text, css = change_text(changes["us"][0], changes["us"][1])
                items += (("보유 종목 전일 대비", text, css),)
            if rows:
                table = ('<div class="table-wrap" role="region" aria-label="미국 보유 종목" tabindex="0"><table><thead><tr>'
                         '<th scope="col">종목</th><th scope="col" class="numeric">보유 수량</th>'
                         '<th scope="col" class="numeric">매입 단가 (원)</th><th scope="col" class="numeric">현재가 (원)</th>'
                         '<th scope="col" class="numeric">평가 금액 (원)</th><th scope="col" class="numeric">전일 대비 (원)</th>'
                         '<th scope="col" class="numeric">평가 손익 (원)</th><th scope="col" class="numeric">수익률 (환율 반영)</th></tr></thead><tbody>'
                         + "".join(overseas_row(r, rows_change.get(("us", r.get("iem_cd")))) for r in rows)
                         + "</tbody></table></div>")
            else:
                table = '<div class="empty">보유 중인 미국 종목이 없습니다.</div>'
            parts.append(section("미국주식 (원화 환산)", f"보유 {len(rows):,}종목", card_grid(items) + table +
                                 '<div class="section-note">금액은 적용 환율로 원화 환산한 값이며, 단가 아래 작은 글씨는 달러 기준입니다. 수익률에는 환율 변동이 반영됩니다. 전일 대비는 직전 거래일 종가 대비 주가 변동분이며 환율 변동은 제외했습니다.</div>'))
        else:
            parts.append(section("미국주식 (원화 환산)", "", error_box(view["overseas_error"])))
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
<a class="btn" href="{HISTORY_PATH}">자동매매 이력</a>
<a class="btn" href="{RULES_PATH}">매매 원칙</a></form>
{sections}</main></body></html>"""


def signal_status(live):
    """신호 종목(QQQ)의 현재 RSI와 신호 상태. 장이 닫혀 있어도 마지막 시세로 참고값을 계산합니다."""
    signal, symbols = trader.load_watchlist()
    if not symbols:
        raise RuntimeError("watchlist.json에 매매 종목이 없습니다.")
    trade = symbols[0]
    signal = signal or trade
    now = trader.et_now()
    quote = trader.us_quote(live, trade)
    sig_quote = quote if signal == trade else trader.us_quote(live, signal)
    closes = trader.us_closes(live, signal, sig_quote["date"], now.strftime("%Y%m%d")) + [sig_quote["price"]]
    value = trader.rsi(closes)
    problem = trader.market_problem(sig_quote, now, False) or trader.market_problem(quote, now, False)
    state = "buy" if value <= trader.BUY_MAX else "sell" if value >= trader.SELL_MIN else "wait"
    kst = datetime.now(KST)
    return dict(signal=signal, trade=trade, value=value, state=state, problem=problem, now_et=now,
                now_kst=kst, sig_price=sig_quote["price"], trade_price=quote["price"],
                bid=quote["bid"], ask=quote["ask"], quote_date=sig_quote["date"], quote_time=sig_quote["time"])


def status_panel(status, error):
    if error:
        return (f'<section class="panel"><h2>현재 신호 상태</h2>'
                f'<div class="notice" role="alert"><strong>조회할 수 없습니다</strong><p>{e(error)}</p></div></section>')
    v, buy_max, sell_min = status["value"], trader.BUY_MAX, trader.SELL_MIN
    text, css = {"buy": ("매수 신호", "up"), "sell": ("매도 신호", "down"), "wait": ("대기 (신호 없음)", "")}[status["state"]]
    if status["state"] == "buy":
        detail = f'RSI {v:.1f} ≤ {buy_max:.0f} → 매수 시각(마감 30분 전)에 {e(status["trade"])}를 예수금 {trader.BUDGET_RATIO * 100:.0f}%로 매수합니다.'
    elif status["state"] == "sell":
        detail = f'RSI {v:.1f} ≥ {sell_min:.0f} → 매도 시각(개장 30분 후)에 {e(status["trade"])} 보유분을 전량 매도합니다.'
    else:
        detail = (f'RSI {v:.1f}는 매수({buy_max:.0f} 이하)·매도({sell_min:.0f} 이상) 어느 구간도 아니라 주문하지 않습니다. '
                  f'매수까지 {v - buy_max:.1f}, 매도까지 {sell_min - v:.1f} 남았습니다.')
    et = status["now_et"]
    minutes = et.hour * 60 + et.minute
    problem = (status["problem"] or "").replace(". 주문하지 않았습니다", "")
    if et.weekday() >= 5:
        market, closed = "주말 — 미국장 휴장", True
    elif minutes < trader.SESSION[0]:
        market, closed = "개장 전 (09:30 ET 개장)", True
    elif minutes > trader.SESSION[1]:
        market, closed = "마감 후 (16:00 ET 마감)", True
    elif problem:
        market, closed = problem, True
    else:
        market, closed = "정규장 진행 중", False
    note = ("" if not closed else
            '<div class="section-note" style="padding:12px 0 0">지금은 미국 정규장이 아니라서 마지막 시세(시간외 포함)로 계산한 참고값입니다. '
            '실제 판단은 실행 시각(장중)의 값으로 합니다.</div>')
    cards = card_grid((
        (f'{e(status["signal"])} RSI({trader.RSI_PERIOD})', f"{v:.1f}", css),
        ("신호 상태", text, css),
        (f'{e(status["signal"])} 현재가', usd(status["sig_price"]), ""),
        (f'{e(status["trade"])} 현재가' + ('' if closed else ' · 호가'),
         usd(status["trade_price"]) + ('' if closed else f' · {usd(status["bid"])}/{usd(status["ask"])}'), ""),
        ("시장 상태", market, ""),
        ("기준 시각", f'{status["now_kst"]:%m/%d %H:%M} KST · {status["now_et"]:%H:%M} ET', ""),
    ))
    return (f'<section class="panel"><h2>현재 신호 상태</h2><p>{detail}</p>{cards}{note}'
            f'<div style="margin-top:14px"><a class="btn" href="{RULES_PATH}">새로고침</a></div></section>')


def render_rules(status=None, status_error=None):
    """자동매매 원칙 도식. 값은 trader.py 설정에서 읽어 규칙과 항상 일치하게 보여줍니다."""
    try:
        signal, symbols = trader.load_watchlist()
    except (OSError, ValueError, RuntimeError):
        signal, symbols = None, []
    signal = signal or (symbols[0] if symbols else "—")
    trade = ", ".join(symbols) or "—"
    buy_max, sell_min = trader.BUY_MAX, trader.SELL_MIN
    ratio = f"{trader.BUDGET_RATIO * 100:.0f}%"
    sw, ew = trader.WINDOWS["sell"], trader.WINDOWS["buy"]
    labels = ", ".join(ACCOUNTS[k]["label"] for k, v in ACCOUNTS.items() if v["auto"])
    skipped = ", ".join(v["label"] for v in ACCOUNTS.values() if not v["auto"])

    def box(x, y, w, h, cls, lines, tcls=""):
        rows = "".join(
            f'<text x="{x + w / 2}" y="{y + 25 + i * 20}" text-anchor="middle" '
            f'class="{"t" if i == 0 else "s"} {tcls if i == 0 else ""}">{e(line)}</text>'
            for i, line in enumerate(lines))
        return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" class="{cls}"/>{rows}'

    def arrow(x1, y1, x2, y2):
        head = f'{x2 - 6},{y2 - 9} {x2 + 6},{y2 - 9} {x2},{y2}'
        return f'<path d="M{x1} {y1} L{x2} {y2 - 6}" class="line"/><polygon points="{head}" class="head"/>'

    def diamond(cx, cy, cls, text, sub):
        pts = f"{cx - 170},{cy} {cx},{cy - 62} {cx + 170},{cy} {cx},{cy + 62}"
        return (f'<polygon points="{pts}" class="{cls}"/>'
                f'<text x="{cx}" y="{cy - 2}" text-anchor="middle" class="t">{e(text)}</text>'
                f'<text x="{cx}" y="{cy + 18}" text-anchor="middle" class="s">{e(sub)}</text>')

    svg = (
        '<svg viewBox="0 0 960 500" role="img" aria-label="RSI 자동매매 매수·매도 흐름도" xmlns="http://www.w3.org/2000/svg">'
        + box(300, 8, 360, 66, "sig-box", [f"① 신호 종목  {signal}", f"일봉 RSI({trader.RSI_PERIOD}) · 마지막 봉은 실행 시점 현재가"])
        + '<path d="M480 74 L480 100 M240 100 L720 100" class="line"/>'
        + arrow(240, 100, 240, 124) + arrow(720, 100, 720, 124)
        # 매도 (왼쪽)
        + box(60, 124, 360, 70, "s-box", ["② 매도 감시 · 개장 30분 후", "10:00 ET = 한국 00:00(동절기) / 23:00(서머타임)"], "s-txt")
        + arrow(240, 194, 240, 226)
        + diamond(240, 290, "n-box", f"{signal} RSI ≥ {sell_min:.0f} ?", f"{trade} 보유 중이면")
        + arrow(240, 352, 300, 396) + '<text x="285" y="380" class="lbl s-txt">예</text>'
        + box(190, 396, 230, 84, "s-box", [f"{trade} 보유 전량 매도", "지정가 = 매수 1호가", "(매도가능수량 전부)"], "s-txt")
        + '<path d="M150 322 L110 396" class="line"/><polygon points="104,388 116,390 110,400" class="head"/>'
        + '<text x="100" y="364" class="lbl">아니오</text>'
        + box(60, 396, 100, 84, "n-box", ["유지", "주문 없음"])
        # 매수 (오른쪽)
        + box(540, 124, 360, 70, "b-box", ["③ 매수 감시 · 마감 30분 전", "15:30 ET = 한국 05:30(동절기) / 04:30(서머타임)"], "b-txt")
        + arrow(720, 194, 720, 226)
        + diamond(720, 290, "n-box", f"{signal} RSI ≤ {buy_max:.0f} ?", "달러 예수금이 있으면")
        + arrow(720, 352, 660, 396) + '<text x="675" y="380" class="lbl b-txt">예</text>'
        + box(540, 396, 230, 84, "b-box", [f"{trade} 매수 (예수금 {ratio})", "지정가 = 매도 1호가", "(매수가능수량 이내)"], "b-txt")
        + '<path d="M810 322 L850 396" class="line"/><polygon points="856,388 844,390 850,400" class="head"/>'
        + '<text x="826" y="364" class="lbl">아니오</text>'
        + box(780, 396, 100, 84, "n-box", ["대기", "주문 없음"])
        + '</svg>')

    gate = [
        ("휴장·조기 폐장", "신호·매매 종목의 시세가 정규장 중이 아니면 주문하지 않고 \"폐장\" 알림만 보냅니다."),
        ("중복 주문 방지", "같은 날·계좌·종목·방향의 주문은 한 번만 냅니다."),
        ("지정가 보정", f"호가가 현재가에서 {trader.MAX_SPREAD * 100:.0f}% 넘게 벗어나면 현재가로 주문합니다."),
        ("대상 계좌 제한", f"자동 주문은 {labels}만. {skipped}는 조회만 합니다."),
        ("결과 알림·기록", "카카오톡으로 결과를 보내고, 주문은 자동매매 이력에 남깁니다."),
        ("서머타임 자동", "미국 동부시간으로 판단해 동절기·서머타임 시각을 자동으로 맞춥니다."),
    ]
    gates = "".join(f'<div class="item"><strong>{e(a)}</strong><span>{e(b)}</span></div>' for a, b in gate)
    settings = (
        ("신호 종목 (RSI 계산)", signal), ("매매 종목", trade),
        ("매수 조건", f"RSI({trader.RSI_PERIOD}) ≤ {buy_max:.0f}"), ("매도 조건", f"RSI({trader.RSI_PERIOD}) ≥ {sell_min:.0f}"),
        ("매수 규모", f"달러 예수금의 {ratio}"), ("매도 규모", "매도가능수량 전량"),
        ("매도 실행 구간 (ET)", f"{sw[0][0]:02d}:{sw[0][1]:02d}~{sw[1][0]:02d}:{sw[1][1]:02d}"),
        ("매수 실행 구간 (ET)", f"{ew[0][0]:02d}:{ew[0][1]:02d}~{ew[1][0]:02d}:{ew[1][1]:02d}"),
    )
    kv = "".join(f"<div><small>{e(a)}</small><b>{e(b)}</b></div>" for a, b in settings)
    marker = ("" if not status else
              f'<div class="marker" style="left:{min(max(status["value"], 0), 100):.1f}%"><i></i>'
              f'<b>현재 {status["value"]:.1f}</b></div>')
    live_panel = status_panel(status, status_error) if (status or status_error) else ""
    return f"""<!doctype html>
<html lang="ko" data-theme="{VIEW['theme']}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">{pwa_head()}
<title>자동매매 원칙 | stockAuto</title>
<style>
{STYLE}
</style></head>
<body>
<header><div class="top"><span class="brand">stockAuto</span><span class="right"><span class="env">자동매매 원칙 · 조회 전용</span>{theme_link()}{logout_link()}</span></div></header>
<main class="rules"><h1>자동매매 원칙</h1><p class="subtitle">{e(signal)}의 RSI로 신호를 판단하고 {e(trade)}를 매매하는 규칙입니다.</p>
<form method="get" action="{BALANCE_PATH}" style="margin-bottom:22px">
<a class="btn" href="{BALANCE_PATH}">계좌 잔액·현황</a><a class="btn" href="{HISTORY_PATH}">자동매매 이력</a></form>
<section class="panel"><h2>매매 흐름도</h2><p>하루 두 번, 미국장 시간에 맞춰 같은 신호(RSI)로 매도와 매수를 각각 판단합니다.</p>
<div class="diagram" role="region" aria-label="매매 흐름도" tabindex="0">{svg}</div></section>
{live_panel}<section class="panel"><h2>RSI 구간</h2><p>{e(signal)} 일봉 RSI({trader.RSI_PERIOD}) 값에 따른 동작입니다.</p>
<div class="barwrap"><div class="bar"><span class="z1" style="flex-grow:{buy_max:.0f}">매수 ≤ {buy_max:.0f}</span><span class="z2" style="flex-grow:{sell_min - buy_max:.0f}">대기</span><span class="z3" style="flex-grow:{100 - sell_min:.0f}">매도 ≥ {sell_min:.0f}</span></div>{marker}</div>
<div class="scale"><span style="left:0">0</span><span style="left:{buy_max:.0f}%">{buy_max:.0f}</span><span style="left:{sell_min:.0f}%">{sell_min:.0f}</span><span style="left:100%">100</span></div></section>
<section class="panel"><h2>현재 설정</h2><p>trader.py와 watchlist.json의 값을 그대로 보여줍니다.</p><div class="kv">{kv}</div></section>
<section class="panel"><h2>안전장치와 공통 규칙</h2><div class="grid2">{gates}</div></section>
</main></body></html>"""


def render_history(rows, acct):
    """자동매매 이력 화면. acct가 "0"이면 전체 계좌."""
    options = '<option value="0">전체</option>' + "".join(
        f'<option value="{key}" {"selected" if key == acct else ""}>{e(info["label"])}</option>'
        for key, info in ACCOUNTS.items() if info["auto"])
    body = "".join(
        f'<tr><td>{e(r.get("time"))}</td><td>{e(r.get("label"))}'
        f'<small>{"모의" if r.get("mode") == "mock" else "실계좌"}</small></td>'
        f'<td><span class="side {"buy" if r.get("side") == "buy" else "sell"}">'
        f'{"매수" if r.get("side") == "buy" else "매도"}</span></td>'
        f'<td><strong>{e(r.get("name"))}</strong><small>{e(r.get("symbol"))}</small></td>'
        f'<td class="numeric">{number(r.get("qty"))}</td><td class="numeric">{usd(r.get("price")) if r.get("currency") == "USD" else won(r.get("price"))}</td>'
        f'<td class="numeric">{number(r.get("rsi"))}</td>'
        f'<td><span class="tag {"ok" if r.get("ok") else "fail"}">{e(r.get("result"))}</span></td></tr>'
        for r in rows)
    if rows:
        content = ('<div class="table-wrap" role="region" aria-label="자동매매 이력" tabindex="0"><table>'
                   '<thead><tr><th scope="col">시각</th><th scope="col">계좌</th><th scope="col">구분</th>'
                   '<th scope="col">종목</th><th scope="col">수량</th><th scope="col">주문가</th>'
                   '<th scope="col">RSI(14)</th><th scope="col">결과</th></tr></thead><tbody>'
                   + body + "</tbody></table></div>")
    else:
        content = '<div class="empty">자동매매 주문 이력이 없습니다.</div>'
    return f"""<!doctype html>
<html lang="ko" data-theme="{VIEW['theme']}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">{pwa_head()}
<title>자동매매 이력 | stockAuto</title>
<style>
{STYLE}
</style></head>
<body>
<header><div class="top"><span class="brand">stockAuto</span><span class="right"><span class="env">자동매매 이력 · 조회 전용</span>{theme_link()}{logout_link()}</span></div></header>
<main><h1>자동매매 이력</h1><p class="subtitle">RSI(14) 자동 매수·매도가 낸 주문 기록입니다. 체결 여부는 주문 내역에서 확인하세요.</p>
<form method="get" action="{HISTORY_PATH}">
<label>계좌<select name="acct">{options}</select></label>
<button type="submit">조회</button>
<a class="btn" href="{BALANCE_PATH}">계좌 잔액·현황</a>
<a class="btn" href="{RULES_PATH}">매매 원칙</a></form>
<section aria-labelledby="result"><div class="result-title"><h2 id="result">이력</h2><span class="count">{len(rows):,}건</span></div>
{content}</section></main></body></html>"""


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
            flags = "Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if self.secure() else "")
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

        def do_POST(self):
            if not self.host_ok():
                self.send_error(403)
                return
            target = urlsplit(self.path)
            if target.path != LOGIN_PATH or not webauth.password_mode():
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
            if target.path in PWA_FILES:
                self.send_file(*PWA_FILES[target.path])
                return
            if target.path not in ("/", "/stockauto/orders", BALANCE_PATH, HISTORY_PATH, RULES_PATH, LOGIN_PATH, LOGOUT_PATH):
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
            if webauth.identity_enabled():
                who, denied = webauth.check_identity(self.headers, self.client_address[0])
                if not who:
                    self.respond(403, render_denied(denied))
                    return
                if target.path in (LOGIN_PATH, LOGOUT_PATH):   # 이메일 모드에는 로그인 화면이 없습니다
                    self.redirect(BALANCE_PATH)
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
            if target.path == HISTORY_PATH:
                acct = query.get("acct", ["0"])[0]
                rows = [r for r in read_trades() if r.get("account") in ACCOUNTS
                        and (acct in ("0", "") or r.get("account") == acct)]
                self.respond(200, render_history(rows, acct))
                return
            acct = query.get("acct", ["1"])[0]
            if acct not in ACCOUNTS:
                acct = "1"
            data, error, http_status = None, None, 200
            try:
                data = ({"domestic": EXAMPLE_BALANCE, "overseas": EXAMPLE_OVERSEAS} if mode == "demo"
                        else account_view(brokers[acct]))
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
        with HTTPServer(("127.0.0.1", args.port), handler_for(args.mode, brokers)) as server:
            url = f"http://127.0.0.1:{server.server_port}{BALANCE_PATH}"
            print(url, flush=True)
            if args.open:
                Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
