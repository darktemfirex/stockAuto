"""RSI(14) 자동 매수·매도 프로그램 (퀀트투자용 계좌 NHPLUG_ACCOUNT2만 적용).

  python trader.py sell            # 09:30 매도 감시·주문
  python trader.py buy             # 15:20 매수 감시·주문
  python trader.py sell --dry-run  # 주문 없이 판단 결과만 출력

규칙
- 매도: 감시 종목 중 보유 종목의 RSI(14) >= SELL_MIN 이면 매도 가능 수량 전량을 현재가 지정가로 매도.
- 매수: 감시 종목 중 RSI(14) <= BUY_MAX 인 종목들에 예수금 x BUDGET_RATIO 를 균등 분할해 현재가 지정가로 매수.
- 주계좌(1)는 절대 주문하지 않습니다. 결과는 카카오톡(나와의 채팅)으로 보냅니다.
"""
import argparse
import json
import math
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone

from accounts import ACCOUNTS, AUTO_ACCOUNT, check_account, record_trade, require_auto_accounts
from stock_auto import LIVE, ROOT, Namuh, kakao, post

KST = timezone(timedelta(hours=9))
RSI_PERIOD = 14
BUY_MAX = 30.0       # RSI 이하면 매수
SELL_MIN = 70.0      # RSI 이상이면 매도
BUDGET_RATIO = 0.30  # 예수금 대비 1회 총 매수 예산
WINDOWS = {"sell": ((9, 25), (11, 0)), "buy": ((15, 15), (15, 29))}  # 실행 허용 시간(KST)
PAUSE = 0.3          # 호출 유량 제한(초당 5건) 대응
WATCHLIST = ROOT / "watchlist.json"
DB = ROOT / "orders.sqlite3"
LOGS = ROOT / "logs"


class MarketClosed(RuntimeError):
    pass


def pause():
    time.sleep(PAUSE)


# ---------- 지표 ----------
def rsi(closes, period=RSI_PERIOD):
    """Wilder RSI. closes는 오래된 순서."""
    if len(closes) < period + 1:
        raise RuntimeError(f"RSI 계산에 필요한 일봉이 부족합니다 ({len(closes)}개)")
    deltas = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(max(d, 0) for d in deltas[:period]) / period
    loss = sum(max(-d, 0) for d in deltas[:period]) / period
    for d in deltas[period:]:
        gain = (gain * (period - 1) + max(d, 0)) / period
        loss = (loss * (period - 1) + max(-d, 0)) / period
    if loss == 0:
        return 100.0 if gain > 0 else 50.0
    return 100 - 100 / (1 + gain / loss)


# ---------- 시세·계좌 ----------
def load_watchlist():
    if not WATCHLIST.is_file():
        raise RuntimeError("watchlist.json이 없습니다.")
    data = json.loads(WATCHLIST.read_text(encoding="utf-8-sig"))
    symbols = []
    for item in data.get("symbols", []):
        code = str(item).strip().upper()
        if len(code) != 6 or not code.isalnum():
            raise RuntimeError(f"watchlist.json의 종목 코드가 올바르지 않습니다: {item}")
        if code not in symbols:
            symbols.append(code)
    return symbols


def quote_closes(live, symbol, today):
    """일봉 종가(오래된 순)와 종목명. 마지막 봉은 오늘의 현재가."""
    result = live.call("/krstock/quote/v1/period", {
        "market_cd": "KRX", "iem_cd": symbol, "edate": today, "array_cnt": "100",
        "gubun": "1", "view_main_yn": "Y"})
    pause()
    bars = result.get("Output_1")
    if not isinstance(bars, list) or not bars:
        raise RuntimeError(f"{symbol} 일봉 조회 실패 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
    bars = sorted(bars, key=lambda b: b["bsop_date"])
    if bars[-1]["bsop_date"] != today:
        raise MarketClosed("오늘 일봉이 없습니다(휴장일로 판단).")
    closes = [int(b["stck_prpr"]) for b in bars]
    name = str((result.get("Output_0") or {}).get("iem_nm") or symbol).lstrip("*")
    return closes, name


def api(broker, path, fields):
    result = broker.call(path, fields)
    pause()
    return result


def balance(broker, account):
    result = api(broker, "/krstock/inquiry/v1/balance", {
        "act_no": account, "bnc_bse_cd": "5", "ltg_aot_dit_cd": "1", "aet_bse": "1",
        "qut_dit_cd": "KRX", "aly_qut_cd": "1"})
    summary = result.get("Output_0")
    if not isinstance(summary, dict) or "dca" not in summary:
        raise RuntimeError(f"잔고 조회 실패 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
    holdings = {row["iem_cd"]: row for row in result.get("Output_1") or []}
    return int(float(summary["dca"])), holdings


def sellable(broker, account, symbol):
    result = api(broker, "/krstock/inquiry/v1/sellableQuantity", {
        "act_no": account, "iem_cd": symbol, "cfd_lon_cd": "00"})
    info = result.get("Output_0")
    if not isinstance(info, dict):
        raise RuntimeError(f"{symbol} 매도가능수량 조회 실패 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
    return int(float(info.get("sll_pbl_qty") or 0))


def buyable(broker, account, symbol, price):
    result = api(broker, "/krstock/inquiry/v1/buyableQuantity", {
        "ost_dit_cd": "1", "act_no": account, "iem_cd": symbol,
        "nmn_pr_tp_cd": "01", "orr_pr": str(price)})
    info = result.get("Output_0")
    if not isinstance(info, dict):
        raise RuntimeError(f"{symbol} 매수가능수량 조회 실패 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
    return int(float(info.get("csh_orr_pbl_qty") or 0))


# ---------- 주문 ----------
def db():
    conn = sqlite3.connect(DB)
    conn.execute("""CREATE TABLE IF NOT EXISTS orders (
        mode TEXT, id TEXT, detail TEXT, result TEXT DEFAULT '확인 필요',
        PRIMARY KEY (mode, id))""")
    return conn


def place(broker, mode, account, side, symbol, qty, price, key, detail, dry):
    """중복 방지 후 지정가 주문. 결과 문장을 돌려줍니다."""
    if dry:
        return "주문 예정(dry-run)"
    with db() as conn:
        try:
            with conn:
                conn.execute("INSERT INTO orders (mode, id, detail) VALUES (?, ?, ?)",
                             (mode, key, detail))
        except sqlite3.IntegrityError:
            return "오늘 이미 처리됨(중복 주문 방지)"
        path = "/krstock/order/v1/" + ("cashBuy" if side == "buy" else "cashSell")
        try:
            result = broker.call(path, dict(
                act_no=account, iem_cd=symbol, orr_qty=str(qty), orr_pr=str(price),
                nmn_pr_tp_cd="01", orr_cnd_dit_cd="00", ssl_nmn_pr_dit_cd="00",
                rmt_mkt_cd="KRX", sor_mkt_sli_yn="N"))
            number = (result.get("Output_0") or {}).get("mkt_orr_no")
            if not str(number).isdigit() or int(number) == 0:
                raise RuntimeError(f"주문번호 없음 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
        except Exception as exc:
            return f"접수 확인 필요! 나무 앱에서 확인하세요 ({exc})"
        with conn:
            conn.execute("UPDATE orders SET result = ? WHERE mode = ? AND id = ?",
                         (f"주문 접수 {number}", mode, key))
        return f"주문 접수 {number}"


# ---------- 계좌별 실행 ----------
def log_trade(key, side, symbol, name, qty, price, value, status, dry):
    if dry or status.startswith("오늘 이미 처리됨"):
        return
    info = ACCOUNTS[key]
    record_trade(account=key, label=info["label"], mode=info["mode"], side=side,
                 symbol=symbol, name=name, qty=qty, price=price, rsi=round(value, 1),
                 result=status, ok=status.startswith("주문 접수"))


def run_sell(live, broker, key, symbols, today, dry):
    info = ACCOUNTS[key]
    account = check_account(post, LIVE, broker.auth(), key)
    _, holdings = balance(broker, account)
    lines = []
    held = [s for s in symbols if s in holdings]
    outside = [h for h in holdings if h not in symbols]
    if not held:
        lines.append("감시 종목 중 보유 종목 없음")
    for symbol in held:
        closes, name = quote_closes(live, symbol, today)
        value, price = rsi(closes), closes[-1]
        if value < SELL_MIN:
            lines.append(f"{name} RSI {value:.1f} 유지")
            continue
        qty = sellable(broker, account, symbol)
        if qty < 1:
            lines.append(f"{name} RSI {value:.1f} 매도 신호, 매도가능수량 0")
            continue
        detail = f"[{info['mode']}] {symbol} 매도 {qty}주 @ {price:,}원"
        status = place(broker, info["mode"], account, "sell", symbol, qty, price,
                       f"auto-{today}-{key}-sell-{symbol}", detail, dry)
        log_trade(key, "sell", symbol, name, qty, price, value, status, dry)
        lines.append(f"{name} RSI {value:.1f} → 매도 {qty}주 @{price:,} | {status}")
    if outside:
        lines.append(f"감시 제외 보유 {len(outside)}종목(자동 매도 안 함)")
    return lines


def run_buy(live, broker, key, symbols, today, dry):
    info = ACCOUNTS[key]
    account = check_account(post, LIVE, broker.auth(), key)
    deposit, _ = balance(broker, account)
    budget = int(deposit * BUDGET_RATIO)
    lines, picks, rsi_view = [], [], []
    for symbol in symbols:
        closes, name = quote_closes(live, symbol, today)
        value = rsi(closes)
        rsi_view.append(f"{name} {value:.0f}")
        if value <= BUY_MAX:
            picks.append((symbol, name, value, closes[-1]))
    lines.append(f"예수금 {deposit:,}원 → 예산 {budget:,}원({int(BUDGET_RATIO * 100)}%)")
    lines.append("RSI: " + ", ".join(rsi_view) if rsi_view else "감시 종목 없음")
    if not picks:
        lines.append("매수 신호 없음")
        return lines
    per = budget // len(picks)
    for symbol, name, value, price in picks:
        qty = per // price
        if qty >= 1:
            qty = min(qty, buyable(broker, account, symbol, price))
        if qty < 1:
            lines.append(f"{name} RSI {value:.1f} 매수 신호, 예산/가능수량 부족으로 건너뜀")
            continue
        detail = f"[{info['mode']}] {symbol} 매수 {qty}주 @ {price:,}원"
        status = place(broker, info["mode"], account, "buy", symbol, qty, price,
                       f"auto-{today}-{key}-buy-{symbol}", detail, dry)
        log_trade(key, "buy", symbol, name, qty, price, value, status, dry)
        lines.append(f"{name} RSI {value:.1f} → 매수 {qty}주 @{price:,} | {status}")
    return lines


# ---------- 알림·로그 ----------
def chunks(text, size=180):
    """카카오 기본 텍스트 템플릿 길이 제한을 피하기 위해 줄 단위로 나눕니다."""
    pieces = []
    for line in text.splitlines():
        pieces += [line[i:i + size] for i in range(0, max(len(line), 1), size)]
    out, current = [], ""
    for line in pieces:
        if current and len(current) + len(line) + 1 > size:
            out.append(current)
            current = ""
        current = (current + chr(10) + line) if current else line
    if current:
        out.append(current)
    return out


def notify(text, dry, send_kakao):
    print(text, flush=True)
    LOGS.mkdir(exist_ok=True)
    with open(LOGS / f"auto_{datetime.now(KST):%Y%m%d}.log", "a", encoding="utf-8") as log:
        log.write(f"--- {datetime.now(KST):%H:%M:%S}\n{text}\n")
    if dry and not send_kakao:
        return
    token = os.environ.get("KAKAO_ACCESS_TOKEN", "").strip()
    if not token:
        print("KAKAO_ACCESS_TOKEN이 없어 카카오톡 알림을 보내지 못했습니다.", flush=True)
        return
    try:
        for part in chunks(text):
            kakao(part, token)
            time.sleep(0.3)
    except RuntimeError as exc:
        print(f"카카오톡 알림 실패 (토큰 만료일 수 있습니다): {exc}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="RSI(14) 자동 매수·매도")
    parser.add_argument("action", choices=("sell", "buy"))
    parser.add_argument("--dry-run", action="store_true", help="주문하지 않고 판단만 출력")
    parser.add_argument("--kakao", action="store_true", help="dry-run에서도 카카오톡 전송")
    parser.add_argument("--force-time", action="store_true", help="실행 허용 시간 검사 생략")
    parser.add_argument("--accounts", default=AUTO_ACCOUNT, help="대상 계좌 번호(2=NHPLUG_ACCOUNT2만 허용)")
    args = parser.parse_args()

    now = datetime.now(KST)
    today = now.strftime("%Y%m%d")
    title = f"[자동매매 {'매도' if args.action == 'sell' else '매수'} {now:%m/%d %H:%M}" \
            f"{' DRY-RUN' if args.dry_run else ''}]"
    keys = [k.strip() for k in args.accounts.split(",") if k.strip()]
    problem = require_auto_accounts(keys, (AUTO_ACCOUNT,))
    if problem:
        sys.exit(problem)

    start, end = WINDOWS[args.action]
    if not args.force_time and not ((now.hour, now.minute) >= start and (now.hour, now.minute) <= end):
        notify(f"{title}\n실행 허용 시간({start[0]:02d}:{start[1]:02d}~{end[0]:02d}:{end[1]:02d})이 아니라 "
               "건너뜀", args.dry_run, args.kakao)
        return

    try:
        symbols = load_watchlist()
        if not symbols:
            notify(f"{title}\nwatchlist.json에 감시 종목이 없습니다.", args.dry_run, args.kakao)
            return
        live = Namuh("live")
        report = [title, f"감시 종목 {len(symbols)}개"]
        for key in keys:
            info = ACCOUNTS[key]
            broker = live if info["mode"] == "live" else Namuh("mock")
            report.append(f"■ {info['label']}")
            try:
                runner = run_sell if args.action == "sell" else run_buy
                report.extend(runner(live, broker, key, symbols, today, args.dry_run))
            except MarketClosed as exc:
                report.append(str(exc))
                break
            except RuntimeError as exc:
                report.append(f"오류: {exc}")
        notify("\n".join(report), args.dry_run, args.kakao)
    except Exception as exc:  # 어떤 실패든 카카오톡으로 알립니다.
        notify(f"{title}\n실행 실패: {type(exc).__name__}: {exc}", args.dry_run, args.kakao)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
