"""RSI(14) 국내주식 자동 매수·매도 프로그램.

  python trader_kr.py buy             # 15:20 매수 감시·주문 (주계좌만)
  python trader_kr.py sell            # 09:30 매도 대기분 처리 (두 계좌의 국내 보유 종목 전체)
  python trader_kr.py buy --dry-run   # 주문 없이 판단 결과만 출력

규칙
- 감시·매수 종목: watchlist_kr.json (KODEX 레버리지 122630, KODEX 반도체레버리지 494310).
- 신호: 미국 QQQ의 일봉 RSI(14)(직전 미국장 마감 종가까지). 종목 자체 RSI는 보지 않습니다.
- 매수(단계매수, 미국과 동일): QQQ RSI가 전일 마감 RSI보다 30·20·15 아래로 처음 내려올 때마다 '첫 매수 때 예수금'의
  30·30·40%를 watchlist_kr.json 비중대로 나눠 한국 현재가 지정가로 매수합니다(accounts.py BUY_STAGES,
  진행 상태 buy_state_kr.json). 전량 매도 뒤에는 기록이 지워져 처음부터 다시 시작합니다.
- 매도: 미국 쪽 판단(trader.py sell)에서 "QQQ RSI 80 돌파 → 첫 70 이하 하락"이 확인되면 sell_state.json에 국내 매도
  대기가 표시됩니다. 대기가 있으면 다음 한국장에서 두 계좌의 국내 보유 종목 전체를 현재가 지정가로 전량 매도하고
  대기를 지웁니다. 대기가 없으면 아무것도 하지 않습니다.
- 결과는 카카오톡(나와의 채팅)으로 보냅니다.
"""
import argparse
import json
import math
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone

from accounts import ACCOUNTS, BUY_STAGES, check_account, record_trade, require_auto_accounts
from kmsg import Brief, buy_wait, heading, order_line, short_err
from market_hours import MarketClosed, MarketStatusError, require_market_open
from stock_auto import LIVE, ROOT, Namuh, kakao, kakao_token, post
from trader import SELL_ARM, SELL_TRIGGER, et_now, load_state, load_weights, save_state, us_closes

BRIEF = Brief()   # 카카오톡으로 보낼 짧은 요약(상세 리포트는 콘솔·로그에만)
KR_ACCOUNTS = ("1",)          # 국내 자동 매수 대상: NHPLUG_ACCOUNT1(주계좌)만 허용
KR_SELL_ACCOUNTS = ("1", "2")  # 국내 자동 매도 대상: 두 계좌

KST = timezone(timedelta(hours=9))
RSI_PERIOD = 14
BUY_STATE = ROOT / "buy_state_kr.json"   # 계좌별 단계매수 진행 상태(첫 매수 예수금·끝낸 단계)
WINDOWS = {"buy": ((15, 15), (15, 29)), "sell": ((9, 25), (15, 15))}  # 실행 허용 시간(KST)
WATCHLIST = ROOT / "watchlist_kr.json"
DB = ROOT / "orders.sqlite3"
LOGS = ROOT / "logs"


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
        raise RuntimeError("watchlist_kr.json이 없습니다.")
    data = json.loads(WATCHLIST.read_text(encoding="utf-8-sig"))
    symbols = []
    for item in data.get("symbols", []):
        code = str(item).strip().upper()
        if len(code) != 6 or not code.isalnum():
            raise RuntimeError(f"watchlist_kr.json의 종목 코드가 올바르지 않습니다: {item}")
        if code not in symbols:
            symbols.append(code)
    return symbols


def quote_closes(live, symbol, today):
    """일봉 종가(오래된 순)와 종목명. 마지막 봉은 오늘의 현재가."""
    result = live.call("/krstock/quote/v1/period", {
        "market_cd": "KRX", "iem_cd": symbol, "edate": today, "array_cnt": "100",
        "gubun": "1", "view_main_yn": "Y"})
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
    return broker.call(path, fields)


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
    require_market_open("XKRX")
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
def log_trade(key, side, symbol, name, qty, price, value, status, dry, **context):
    if dry or status.startswith("오늘 이미 처리됨"):
        return
    info = ACCOUNTS[key]
    record_trade(account=key, label=info["label"], mode=info["mode"], side=side,
                 symbol=symbol, name=name, qty=qty, price=price, currency="KRW",
                 rsi=round(value, 1) if value is not None else None,
                 result=status, ok=status.startswith("주문 접수"), **context)


def run_sell(live, broker, key, today, dry, sell_signal=None):
    """계좌의 국내 보유 종목 전체를 현재가 지정가로 전량 매도합니다."""
    info = ACCOUNTS[key]
    account = check_account(post, LIVE, broker.auth(), key)
    _, holdings = balance(broker, account)
    held = [code for code, row in holdings.items() if float(row.get("itg_bnc_qty") or 0) > 0]
    if not held:
        BRIEF.add(info["label"], "보유 종목 없음")
        if not dry:
            clear_buy_state(key)
        return ["국내 보유 종목 없음"]
    lines = []
    for symbol in held:
        closes, name = quote_closes(live, symbol, today)   # 휴장이면 MarketClosed
        price = closes[-1]
        qty = sellable(broker, account, symbol)
        if qty < 1:
            lines.append(f"{name} 매도가능수량 0")
            BRIEF.add(info["label"], f"{name} 매도가능수량 0")
            continue
        detail = f"[{info['mode']}] {symbol} 매도 {qty}주 @ {price:,}원"
        status = place(broker, info["mode"], account, "sell", symbol, qty, price,
                       f"auto-{today}-{key}-sell-{symbol}", detail, dry)
        saved = sell_signal or {}
        log_trade(key, "sell", symbol, name, qty, price, saved.get("value"), status, dry,
                  signal=saved.get("symbol"), signal_day=saved.get("day"),
                  arm=SELL_ARM, trigger=SELL_TRIGGER)
        lines.append(f"{name} 매도 {qty}주 @{price:,} | {status}")
        BRIEF.add(info["label"], order_line(name, qty, f"{price:,}원", status))
    if not dry:
        clear_buy_state(key)   # 전량 매도했으니 단계매수를 처음부터 다시 시작
    return lines


def signal_rsi(live, signal):
    """신호 종목(미국 QQQ)의 (현재 RSI, 전일 마감 RSI). 한국 15:20에는 미국장이 닫혀 있어 마지막 봉이 확정 종가입니다."""
    tomorrow = (et_now() + timedelta(days=1)).strftime("%Y%m%d")
    closes = us_closes(live, signal, tomorrow, tomorrow)
    return rsi(closes), rsi(closes[:-1])


def load_buy_state():
    """계좌별 단계매수 진행 상태. {계좌키: {"ref": 첫 매수 때 예수금(원), "done": [끝낸 RSI 기준값], "since": 날짜}}"""
    try:
        data = json.loads(BUY_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_buy_state(state):
    BUY_STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def clear_buy_state(key):
    """전량 매도 뒤 단계매수 기록을 지워 다음 매수를 처음부터 시작합니다."""
    state = load_buy_state()
    if state.pop(key, None) is not None:
        save_buy_state(state)


def run_buy(live, broker, key, symbols, today, dry, signal="QQQ"):
    """QQQ RSI가 전일 대비 30·20·15 아래로 처음 내려올 때마다 첫 매수 때 예수금의 30·30·40%씩 매수합니다."""
    info = ACCOUNTS[key]
    account = check_account(post, LIVE, broker.auth(), key)
    deposit, _ = balance(broker, account)
    state = load_buy_state()
    cycle = state.get(key) or {}
    ref = int(cycle.get("ref") or 0)
    done = [float(x) for x in cycle.get("done") or []]
    lines = [f"예수금 {deposit:,}원" + (f" · 단계매수 기준 예수금 {ref:,}원" if ref else " · 단계매수 시작 전")]
    value, prev = signal_rsi(live, signal)   # 모든 종목이 같은 신호(QQQ RSI)를 씁니다
    quotes = {}
    for symbol in symbols:
        closes, name = quote_closes(live, symbol, today)   # 한국 현재가와 휴장 여부 확인
        quotes[symbol] = (name, closes[-1])
    stages = " / ".join(f"{t:.0f}→{p * 100:.0f}%" + ("(완료)" if t in done else "") for t, p in BUY_STAGES)
    lines.append(f"RSI 신호: {signal} 전일 {prev:.1f} → 현재 {value:.1f} | 단계: {stages}")
    BRIEF.buy_signal(signal, prev, value)
    due = [(t, p) for t, p in BUY_STAGES if t not in done and prev > t >= value]
    if not due:
        lines.append("단계 매수 없음")
        left = [f"{t:.0f}" for t, _ in BUY_STAGES if t not in done]
        BRIEF.add(info["label"], buy_wait(left) + f" · 예수금 {deposit:,}원")
        return lines
    pct = sum(p for _, p in due)
    base = ref or deposit   # 처음 매수 때의 예수금이 기준
    budget = min(int(base * pct), deposit)
    names = "·".join(f"{t:.0f}" for t, _ in due)
    lines.append(f"{names} 하향 → 기준 예수금 {base:,}원 x {pct * 100:.0f}% = {int(base * pct):,}원 (현재 예수금 한도 {budget:,}원)")
    weights = load_weights(symbols, WATCHLIST)
    total = sum(weights.values())
    accepted = False
    for symbol in symbols:
        name, price = quotes[symbol]
        per = int(budget * weights[symbol] / total)   # 비중대로 나눈 이 종목의 예산
        lines.append(f"{name} 비중 {weights[symbol] / total * 100:.0f}% → 예산 {per:,}원")
        qty = per // price
        if qty >= 1:
            qty = min(qty, buyable(broker, account, symbol, price))
        if qty < 1:
            lines.append(f"{name} 예산/가능수량 부족으로 건너뜀")
            BRIEF.add(info["label"], f"{name} {names}단계 예산·가능수량 부족")
            continue
        detail = f"[{info['mode']}] {symbol} 매수 {qty}주 @ {price:,}원"
        try:
            status = place(broker, info["mode"], account, "buy", symbol, qty, price,
                           f"auto-{today}-{key}-buy-{symbol}", detail, dry)
        except MarketStatusError as exc:
            lines.append(str(exc))
            BRIEF.add(info["label"], str(exc))
            break
        log_trade(key, "buy", symbol, name, qty, price, value, status, dry,
                  signal=signal, previous_rsi=round(prev, 1), stages=names, budget_ratio=pct)
        lines.append(f"{name} RSI {value:.1f} → 매수 {qty}주 @{price:,} | {status}")
        BRIEF.add(info["label"], order_line(name, qty, f"{price:,}원", status, names, pct))
        accepted = accepted or status.startswith("주문 접수")
    if accepted and not dry:
        state[key] = {"ref": base, "done": sorted({*done, *(t for t, _ in due)}, reverse=True),
                      "since": cycle.get("since") or datetime.now(KST).strftime("%Y-%m-%d")}
        save_buy_state(state)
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


def notify(text, dry, send_kakao, short=None):
    """text(상세)는 콘솔·로그에, short(요약)가 있으면 카카오톡에는 요약만 보냅니다."""
    print(text, flush=True)
    LOGS.mkdir(exist_ok=True)
    with open(LOGS / f"auto_{datetime.now(KST):%Y%m%d}.log", "a", encoding="utf-8") as log:
        log.write(f"--- {datetime.now(KST):%H:%M:%S}\n{text}\n")
    if dry and short is not None:
        print("\n--- 카카오톡 요약 미리보기 ---\n" + short, flush=True)
    if dry and not send_kakao:
        return
    if short is not None:
        text = short
    try:
        token = kakao_token()
        if not token:
            print("카카오 토큰이 없어 알림을 보내지 못했습니다. python kakao_auth.py를 실행하세요.", flush=True)
            return
        for part in chunks(text):
            kakao(part, token)
            time.sleep(0.3)
    except RuntimeError as exc:
        print(f"카카오톡 알림 실패 (토큰 만료일 수 있습니다): {exc}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="RSI(14) 국내주식 자동 매수·매도")
    parser.add_argument("action", choices=("buy", "sell"))
    parser.add_argument("--dry-run", action="store_true", help="주문하지 않고 판단만 출력")
    parser.add_argument("--kakao", action="store_true", help="dry-run에서도 카카오톡 전송")
    parser.add_argument("--force-time", action="store_true", help="실행 허용 시간 검사 생략")
    parser.add_argument("--accounts", default=None, help="대상 계좌 번호(매수: 1만, 매도: 1,2)")
    args = parser.parse_args()

    now = datetime.now(KST)
    today = now.strftime("%Y%m%d")
    sell = args.action == "sell"
    title = f"[국내 자동{'매도' if sell else '매수'} {now:%m/%d %H:%M}{' DRY-RUN' if args.dry_run else ''}]"
    head = heading("국내", args.action, now, args.dry_run)
    allowed = KR_SELL_ACCOUNTS if sell else KR_ACCOUNTS
    keys = [k.strip() for k in (args.accounts or ",".join(allowed)).split(",") if k.strip()]
    problem = require_auto_accounts(keys, allowed)
    if problem:
        sys.exit(problem)
    state = load_state() if sell else None
    start, end = WINDOWS[args.action]
    if not args.force_time and not ((now.hour, now.minute) >= start and (now.hour, now.minute) <= end):
        notify(f"{title}\n실행 허용 시간({start[0]:02d}:{start[1]:02d}~{end[0]:02d}:{end[1]:02d})이 아니라 "
               "건너뜀", args.dry_run, args.kakao,
               f"{head}\n오류: 실행 허용 시간({start[0]:02d}:{start[1]:02d}~{end[0]:02d}:{end[1]:02d}) 밖이라 건너뜀")
        return

    if sell:
        saved = state.get("sell_signal") or {}
        BRIEF.sell_signal(saved.get("symbol", "QQQ"), saved.get("value"), saved.get("day"),
                          SELL_ARM, SELL_TRIGGER)
    if sell and not state["kr_pending"]:
        BRIEF.add(None, "→ 매도 신호 없음")
        # 미국 쪽에서 매도 신호가 나지 않았어도 짧게 알립니다(주문 없음).
        notify(f"{title}\n미국 매도 신호 없음 - 국내 매도 대기 없음", args.dry_run, args.kakao,
               BRIEF.build(head))
        return

    try:
        if not (args.force_time and args.dry_run):
            require_market_open("XKRX")
        if sell:
            live = Namuh("live")
            report = [title, f"미국 신호(QQQ RSI 80 돌파 후 70 이하 하락)로 대기 중인 국내 매도 ({state.get('kr_since')} 판단)"]
            ok = True
            for key in keys:
                report.append(f"■ {ACCOUNTS[key]['label']}")
                try:
                    report.extend(run_sell(live, live, key, today, args.dry_run, state.get("sell_signal")))
                except MarketClosed as exc:
                    ok = False
                    report.append(str(exc))
                    BRIEF.add(None, "→ 휴장 - 다음 거래일에 재시도")
                    break
                except RuntimeError as exc:
                    ok = False
                    report.append(f"오류: {exc}")
                    BRIEF.add(ACCOUNTS[key]["label"], short_err(exc))
            BRIEF.add(None, "→ 전량 매도 신호" if ok else "→ 매도 일부 실패 · 대기 유지")
            if ok:
                report.append("국내 매도 대기를 해제했습니다.")
                if not args.dry_run:
                    state.update(kr_pending=False)
                    save_state(state)
            else:
                report.append("일부 실패 → 매도 대기를 유지하고 다음 실행에서 다시 시도합니다.")
            notify("\n".join(report), args.dry_run, args.kakao, BRIEF.build(head))
            return
        symbols = load_watchlist()
        if not symbols:
            notify(f"{title}\nwatchlist_kr.json에 감시 종목이 없습니다.", args.dry_run, args.kakao,
                   f"{head}\n오류: watchlist_kr.json에 감시 종목 없음")
            return
        live = Namuh("live")
        report = [title, f"감시 종목 {len(symbols)}개"]
        for key in keys:
            info = ACCOUNTS[key]
            broker = live if info["mode"] == "live" else Namuh("mock")
            report.append(f"■ {info['label']}")
            try:
                report.extend(run_buy(live, broker, key, symbols, today, args.dry_run))
            except MarketClosed as exc:
                report.append(str(exc))
                BRIEF.add(None, "→ 휴장 - 오늘은 매수하지 않음")
                break
            except RuntimeError as exc:
                report.append(f"오류: {exc}")
                BRIEF.add(info["label"], short_err(exc))
        notify("\n".join(report), args.dry_run, args.kakao, BRIEF.build(head))
    except MarketClosed as exc:
        notify(f"{title}\n{exc}", args.dry_run, args.kakao, f"{head}\n{exc}")
    except Exception as exc:  # 어떤 실패든 카카오톡으로 알립니다.
        notify(f"{title}\n실행 실패: {type(exc).__name__}: {exc}", args.dry_run, args.kakao,
               f"{head}\n{short_err(exc)}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
