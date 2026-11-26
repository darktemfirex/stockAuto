import argparse
from datetime import date, datetime, timedelta, timezone
from getpass import GetPassWarning, getpass
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import os
import time
import warnings
import webbrowser
from urllib.parse import parse_qs, urlsplit

from accounts import ACCOUNTS, check_account, read_trades
from stock_auto import LIVE, Namuh, post

KST = timezone(timedelta(hours=9))
BALANCE_PATH = "/stockauto/balance"
HISTORY_PATH = "/stockauto/history"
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


def account_view(broker):
    """국내+미국 현황. 한쪽이 실패해도 다른 쪽은 보여줍니다."""
    account = check_account(post, LIVE, broker.auth(), broker.account_key)
    view = {"domestic": None, "domestic_error": None, "overseas": None, "overseas_error": None}
    try:
        view["domestic"] = balance_view(broker)
    except RuntimeError as exc:
        view["domestic_error"] = str(exc)
    try:
        view["overseas"] = overseas_view(broker, account)
    except RuntimeError as exc:
        view["overseas_error"] = str(exc)
    return view


STYLE = """:root {color-scheme:light; --ink:#142420; --muted:#50665d; --line:#dce6e0; --accent:#11614a}
* {box-sizing:border-box}
body {margin:0;background:#f2f6f3;color:var(--ink);font:15px/1.5 "Malgun Gothic",system-ui,sans-serif}
header {background:#132e26;color:white}
.top,main {max-width:1240px;margin:auto;padding-inline:clamp(18px,5vw,56px)}
.top {min-height:64px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.brand {font-size:19px;font-weight:800;letter-spacing:-.02em}
.env {font-size:13px;color:#d9efe4;border:1px solid #618074;border-radius:40px;padding:4px 12px}
main {padding-top:46px;padding-bottom:64px}
h1 {margin:0;font-size:clamp(30px,5vw,46px);letter-spacing:-.07em;line-height:1.15}
.subtitle {margin:11px 0 28px;color:var(--muted)}
form,section {background:white;border:1px solid var(--line);border-radius:14px}
form {display:flex;flex-wrap:wrap;align-items:end;gap:16px;padding:20px;margin-bottom:22px}
label {display:grid;gap:6px;color:var(--muted);font-size:13px;font-weight:700}
input,select,button {font:inherit;min-height:44px;border-radius:7px;padding:8px 12px}
input,select {background:#fff;border:1px solid #acbdb3;color:var(--ink);min-width:132px}
button {background:var(--accent);border:1px solid var(--accent);color:white;font-weight:700;min-width:100px;cursor:pointer}
button:hover {background:#084b37}
.btn {display:inline-flex;align-items:center;justify-content:center;min-height:44px;border-radius:7px;padding:8px 14px;border:1px solid var(--accent);color:var(--accent);background:#fff;font-weight:700;text-decoration:none}
.btn:hover {background:#eef6f2}
.tag {display:inline-block;border-radius:20px;padding:2px 9px;font-size:12px;font-weight:700;background:#eef2ef}
.ok {color:#11614a;background:#e6f4ee} .fail {color:#8a3035;background:#fcecee}
:focus-visible {outline:3px solid #196fbe;outline-offset:3px}
.result-title {padding:16px 20px;display:flex;align-items:center;gap:10px}
h2 {font-size:17px;margin:0} .count {color:var(--muted);font-size:13px}
.table-wrap {overflow:auto}
table {border-collapse:collapse;width:100%;min-width:810px}
th,td {padding:13px 15px;border-top:1px solid var(--line);text-align:left;vertical-align:middle;white-space:nowrap}
th {color:var(--muted);background:#f6f9f7;font-size:12px}
th.numeric, .numeric {text-align:right;font-variant-numeric:tabular-nums}
tbody tr:hover {background:#f6faf7}
small {display:block;color:var(--muted);font-size:12px}
small:empty {display:none}
.side {display:inline-block;background:#eef2ef;padding:3px 9px;border-radius:20px;font-size:12px;font-weight:700}
.buy {color:#9b3037;background:#fcecee} .sell {color:#234a99;background:#edf2fd}
.cards {display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;padding:0 20px 20px}
.card {border:1px solid var(--line);border-radius:10px;padding:12px 14px;background:#f9fbfa}
.card span {display:block;color:var(--muted);font-size:12px;font-weight:700}
.card strong {display:block;font-size:20px;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.section-note {padding:0 20px 14px;color:var(--muted);font-size:12px}
section + section {margin-top:22px}
.up {color:#c0262d} .down {color:#1f4fb0}
.empty,.notice {border-top:1px solid var(--line);padding:36px 20px;text-align:center;color:var(--muted)}
.notice {color:#8a3035;overflow-wrap:anywhere} .notice p {margin:6px 0 0}
@media(max-width:520px) {main {padding-top:30px} form {gap:10px} label {flex:1} button {width:100%}}"""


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


def holding_row(row):
    return (f'<tr><td><strong>{e(row.get("iem_nm")) or "—"}</strong><small>{e(row.get("iem_cd"))}</small></td>'
            f'<td class="numeric">{won(row.get("itg_bnc_qty"), "주")}</td>'
            f'<td class="numeric">{won(row.get("phs_pr"))}</td>'
            f'<td class="numeric">{won(row.get("now_pr"))}</td>'
            f'<td class="numeric">{won(row.get("eal_amt"))}</td>'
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


def overseas_row(row):
    return (f'<tr><td><strong>{e(row.get("iem_nm")) or "—"}</strong>'
            f'<small>{e(row.get("iem_cd"))} · {e(row.get("fc_sec_trd_nat_nm"))}</small></td>'
            f'<td class="numeric">{won(row.get("cns_bse_bnc_qty"), "주")}</td>'
            f'<td class="numeric">{won(row.get("phs_uit_pr"))}<small>{usd(row.get("fc_phs_uit_pr"))}</small></td>'
            f'<td class="numeric">{won(row.get("end_pr"))}<small>{usd(row.get("fc_sec_end_pr"))}</small></td>'
            f'<td class="numeric">{won(row.get("krw_eal_amt"))}</td>'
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
        # 통합(원화): 국내 총자산은 외화 예수금(원화환산)을 이미 포함하므로 미국 주식 평가금액만 더합니다.
        if domestic and overseas:
            total = float(domestic[0].get("tot_aet_amt") or 0) + float(overseas[0].get("eal_amt_sum") or 0)
            fx = next((r.get("tdt_sby_bse_xcg_rt") for r in overseas[1] if r.get("tdt_sby_bse_xcg_rt")), None)
            parts.append(section("통합 (원화 환산)", "", card_grid((
                ("통합 총자산", won(total), ""),
                ("국내 총자산", won(domestic[0].get("tot_aet_amt")), ""),
                ("미국 주식 평가금액", won(overseas[0].get("eal_amt_sum")), ""),
                ("적용 환율 (USD/KRW)", f"{float(fx):,.2f}원" if fx else "—", ""))) +
                '<div class="section-note">국내 총자산에는 외화 예수금(원화 환산)이 포함되어 있어 중복해서 더하지 않았습니다.</div>'))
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
            if holdings:
                table = ('<div class="table-wrap" role="region" aria-label="국내 보유 종목" tabindex="0"><table><thead><tr>'
                         '<th scope="col">종목</th><th scope="col" class="numeric">보유 수량</th>'
                         '<th scope="col" class="numeric">매입 단가</th><th scope="col" class="numeric">현재가</th>'
                         '<th scope="col" class="numeric">평가 금액</th><th scope="col" class="numeric">평가 손익</th>'
                         '<th scope="col" class="numeric">수익률</th></tr></thead><tbody>'
                         + "".join(map(holding_row, holdings)) + "</tbody></table></div>")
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
            if rows:
                table = ('<div class="table-wrap" role="region" aria-label="미국 보유 종목" tabindex="0"><table><thead><tr>'
                         '<th scope="col">종목</th><th scope="col" class="numeric">보유 수량</th>'
                         '<th scope="col" class="numeric">매입 단가 (원)</th><th scope="col" class="numeric">현재가 (원)</th>'
                         '<th scope="col" class="numeric">평가 금액 (원)</th><th scope="col" class="numeric">평가 손익 (원)</th>'
                         '<th scope="col" class="numeric">수익률 (환율 반영)</th></tr></thead><tbody>'
                         + "".join(map(overseas_row, rows)) + "</tbody></table></div>")
            else:
                table = '<div class="empty">보유 중인 미국 종목이 없습니다.</div>'
            parts.append(section("미국주식 (원화 환산)", f"보유 {len(rows):,}종목", card_grid(items) + table +
                                 '<div class="section-note">금액은 적용 환율로 원화 환산한 값이며, 단가 아래 작은 글씨는 달러 기준입니다. 수익률에는 환율 변동이 반영됩니다.</div>'))
        else:
            parts.append(section("미국주식 (원화 환산)", "", error_box(view["overseas_error"])))
        sections = "".join(parts)
    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>계좌 잔액·현황 | stockAuto</title>
<style>
{STYLE}
</style></head>
<body>
<header><div class="top"><span class="brand">stockAuto</span><span class="env">{environment} · 조회 전용</span></div></header>
<main><h1>계좌 잔액·현황</h1><p class="subtitle">국내주식과 미국주식을 원화 기준으로 확인합니다.</p>
<form method="get" action="{BALANCE_PATH}">
<label>계좌<select name="acct">{acct_options}</select></label>
<button type="submit">조회</button>
<a class="btn" href="{HISTORY_PATH}">자동매매 이력</a></form>
{sections}</main></body></html>"""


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
<html lang="ko">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>자동매매 이력 | stockAuto</title>
<style>
{STYLE}
</style></head>
<body>
<header><div class="top"><span class="brand">stockAuto</span><span class="env">자동매매 이력 · 조회 전용</span></div></header>
<main><h1>자동매매 이력</h1><p class="subtitle">RSI(14) 자동 매수·매도가 낸 주문 기록입니다. 체결 여부는 주문 내역에서 확인하세요.</p>
<form method="get" action="{HISTORY_PATH}">
<label>계좌<select name="acct">{options}</select></label>
<button type="submit">조회</button>
<a class="btn" href="{BALANCE_PATH}">계좌 잔액·현황</a></form>
<section aria-labelledby="result"><div class="result-title"><h2 id="result">이력</h2><span class="count">{len(rows):,}건</span></div>
{content}</section></main></body></html>"""


def handler_for(mode, brokers):
    class Dashboard(BaseHTTPRequestHandler):
        timeout = 5

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.send_error(403)
                return
            target = urlsplit(self.path)
            if target.path not in ("/", "/stockauto/orders", BALANCE_PATH, HISTORY_PATH):
                self.send_error(404)
                return
            if target.path in ("/", "/stockauto/orders"):  # 이전 주소(즐겨찾기)는 잔액 화면으로
                self.send_response(302)
                self.send_header("Location", BALANCE_PATH)
                self.end_headers()
                return
            query = parse_qs(target.query, keep_blank_values=True)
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
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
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
