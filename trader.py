"""RSI(14) 미국주식 자동 매수·매도 프로그램 (주계좌·퀀트투자용 계좌에 적용).

  python trader.py sell            # 개장 30분 후(10:00 ET) 매도 감시·주문
  python trader.py buy             # 마감 30분 전(15:30 ET) 매수 감시·주문
  python trader.py sell --dry-run  # 주문 없이 판단 결과만 출력

규칙
- 신호: watchlist.json의 signal_symbol(QQQ) 일봉 RSI(14). 매매는 symbols에 지정한 종목로 합니다.
- 매도: 신호 RSI가 80 이상이 되어 고점으로 기록된 뒤 처음 70 이하로 내려오면 보유 종목 전량을 지정가로 매도(매도 뒤 단계매수 기록 초기화).
- 매수(단계매수): 신호 RSI가 전일 마감 RSI보다 30·20·15 아래로 처음 내려올 때마다 '첫 매수 때 예수금'의 30·30·40%를 지정가로 매수.
  (accounts.py BUY_STAGES, 진행 상태는 buy_state.json. 하루에 여러 기준을 한꺼번에 내려가면 해당 단계 비율을 합산해 매수)
- 지정가는 매수=매도1호가(체결 우선), 매도=매수1호가. 호가가 현재가와 2% 넘게 벌어지면 현재가를 씁니다.
- 실행 시각은 미국 동부시간(서머타임 자동 반영) 기준이며, 허용 구간 밖이면 조용히 건너뜁니다.
- 대상 계좌는 주계좌(1)와 퀀트투자용(2)뿐입니다. 결과는 카카오톡(나와의 채팅)으로 보냅니다.
"""
import argparse
import atexit
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone

import snapshots
from accounts import (ACCOUNTS, AUTO_ACCOUNTS, BUY_STAGES, RULES, check_account, is_buy, is_sell, record_trade,
                      require_auto_accounts, rule_text)
from kmsg import Brief, buy_wait, heading, order_line, short_err
from market_hours import MarketClosed, MarketStatusError, require_market_open
from stock_auto import LIVE, ROOT, Namuh, kakao, kakao_token, post

KST = timezone(timedelta(hours=9))
RSI_PERIOD = 14
# 계좌별 매수·매도 기준은 accounts.py의 RULES에 있습니다. 아래 값은 퀀트투자용(계좌 2) 기준 참고값입니다.
BUY_MAX = RULES["2"]["buy_max"]      # RSI 이하면 매수
SELL_ENABLED = True   # False로 바꾸면 자동 매도가 전부 멈춥니다
SELL_ARM = 80.0       # 신호 RSI가 이 값 이상이 되면 '고점 도달'로 기록
SELL_TRIGGER = 70.0   # 고점 도달 뒤 신호 RSI가 이 값 이하로 처음 내려오면 보유 종목 전량 매도
BRIEF = Brief()   # 카카오톡으로 보낼 짧은 요약(상세 리포트는 콘솔·로그에만)
BUY_STATE = ROOT / "buy_state.json"   # 계좌별 단계매수 진행 상태(첫 매수 예수금·끝낸 단계)
STATE = ROOT / "sell_state.json"   # 고점 기록과 국내 매도 대기 상태(두 계좌 공통, 신호가 같으므로)
BUDGET_RATIO = 1.00  # 달러 예수금 대비 1회 총 매수 예산(1.0 = 전량 매수)
MAX_SPREAD = 0.02    # 호가가 현재가에서 이 비율 넘게 벗어나면 현재가 사용
# 실행 허용 구간(미국 동부시간 ET): 개장(09:30) 30분 후 = 10:00, 마감(16:00) 30분 전 = 15:30
WINDOWS = {"sell": ((9, 55), (10, 30)), "buy": ((15, 25), (15, 55))}
TARGETS = {"sell": "개장 30분 후 10:00 ET", "buy": "마감 30분 전 15:30 ET"}
SESSION = (9 * 60 + 30, 16 * 60)   # 정규장(분)
WATCHLIST = ROOT / "watchlist.json"
DB = ROOT / "orders.sqlite3"
LOGS = ROOT / "logs"


# ---------- 시간 (미국 동부, 서머타임 자동) ----------
def nth_sunday(year, month, n):
    first = datetime(year, month, 1)
    return 1 + (6 - first.weekday()) % 7 + 7 * (n - 1)


def et_offset(utc):
    year = utc.year
    start = datetime(year, 3, nth_sunday(year, 3, 2), 7, tzinfo=timezone.utc)  # 3월 둘째 일 02:00 EST
    end = datetime(year, 11, nth_sunday(year, 11, 1), 6, tzinfo=timezone.utc)  # 11월 첫째 일 02:00 EDT
    return timedelta(hours=-4) if start <= utc < end else timedelta(hours=-5)


def et_now():
    utc = datetime.now(timezone.utc)
    return (utc + et_offset(utc)).replace(tzinfo=None)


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
    def ticker(item):
        code = str(item).strip().upper()
        if not code.isalpha() or not 1 <= len(code) <= 5:
            raise RuntimeError(f"watchlist.json의 미국 종목 티커가 올바르지 않습니다: {item}")
        return code

    symbols = []
    for item in data.get("symbols", []):
        code = ticker(item)
        if code not in symbols:
            symbols.append(code)
    signal = ticker(data["signal_symbol"]) if data.get("signal_symbol") else None
    return signal, symbols


def load_weights(symbols, path=WATCHLIST):
    """종목별 매수 비중(상대값). watchlist의 "weights"에 적고, 없는 종목은 1로 봅니다. 예: QLD 5 : BITO 5 = 50·50%."""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    raw = {str(k).strip().upper(): v for k, v in (data.get("weights") or {}).items()}
    weights = {}
    for symbol in symbols:
        try:
            weights[symbol] = float(raw.get(symbol, 1))
        except (TypeError, ValueError):
            raise RuntimeError(f"{path.name}의 weights 값이 숫자가 아닙니다: {symbol}") from None
        if weights[symbol] <= 0:
            raise RuntimeError(f"{path.name}의 weights는 0보다 커야 합니다: {symbol}")
    return weights


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def api(broker, path, fields):
    return broker.call(path, fields)


def us_quote(live, symbol):
    result = api(live, "/gbstock/quote/v1/current", {"iem_cd": symbol})
    q = result.get("Output_0")
    if not isinstance(q, dict) or number(q.get("trdprc")) <= 0:
        raise RuntimeError(f"{symbol} 시세 조회 실패 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
    return dict(name=str(q.get("iem_nm") or symbol), price=number(q["trdprc"]),
                bid=number(q.get("best_bid1")), ask=number(q.get("best_ask1")),
                date=str(q.get("trade_date") or ""), time=str(q.get("quote_time") or "0").zfill(6))


def market_problem(q, now, force):
    """정규장 진행 중이 아니면 이유를, 정상이면 None을 돌려줍니다."""
    if force:
        return None
    if q["date"] != now.strftime("%Y%m%d"):
        return "오늘은 미국장 휴장입니다. 주문하지 않았습니다"
    quote_min = int(q["time"][:2]) * 60 + int(q["time"][2:4])
    if not SESSION[0] <= quote_min <= SESSION[1]:
        return "미국 정규장이 열려 있지 않습니다. 주문하지 않았습니다"
    if now.hour * 60 + now.minute - quote_min > 10:
        return "미국장이 이미 폐장했습니다(조기 폐장 등). 주문하지 않았습니다"
    return None


def us_closes(live, symbol, before_date, today):
    """오늘 이전 일봉 종가(오래된 순)."""
    result = api(live, "/gbstock/quote/v1/period", {
        "iem_cd": symbol, "end_dt": today, "count": "100", "maxavg": "5", "gubun": "3",
        "xtick": "0001", "today_cls": "0", "market_cls": "1"})
    bars = result.get("Output_1")
    if not isinstance(bars, list) or not bars:
        raise RuntimeError(f"{symbol} 일봉 조회 실패 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
    rows = sorted((str(b.get("trade_date")), number(b.get("close_prc"))) for b in bars
                  if str(b.get("trade_date") or "") < before_date and number(b.get("close_prc")) > 0)
    return [close for _, close in rows]


def limit_price(q, side):
    ref = q["ask"] if side == "buy" else q["bid"]
    if ref <= 0 or abs(ref - q["price"]) / q["price"] > MAX_SPREAD:
        ref = q["price"]
    return round(ref, 2)


def usd_cash(broker, account):
    result = api(broker, "/gbstock/inquiry/v1/margin", {"act_no": account})
    rows = result.get("Output_0")
    if not isinstance(rows, list):
        raise RuntimeError(f"외화 예수금 조회 실패 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
    for row in rows:
        if row.get("cur_cd") == "USD":
            return number(row.get("fc_dca"))
    return 0.0


def us_amount(broker, account, symbol, pcs, price):
    """pcs 2 = 매수가능수량, 3 = 매도가능수량."""
    result = api(broker, "/gbstock/inquiry/v1/buyableAmount", {
        "act_no": account, "pcs_dit": pcs, "fc_sec_trd_nat_cd": "200", "iem_cd": symbol,
        "fc_orr_uit_pr": price, "wtm_cur_knd_cd": "1", "oss_orr_knd_cd": "3",
        "ahi_nmn_pr_tp_cd": "00", "cfd_lon_cd": "00"})
    info = result.get("Output_0")
    if not isinstance(info, dict):
        raise RuntimeError(f"{symbol} 가능수량 조회 실패 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
    return info


# ---------- 주문 ----------
def db():
    conn = sqlite3.connect(DB)
    conn.execute("""CREATE TABLE IF NOT EXISTS orders (
        mode TEXT, id TEXT, detail TEXT, result TEXT DEFAULT '확인 필요',
        PRIMARY KEY (mode, id))""")
    return conn


def place(broker, account, side, symbol, qty, price, key, detail, dry):
    """중복 방지 후 미국주식 지정가 주문. 결과 문장을 돌려줍니다."""
    if dry:
        return "주문 예정(dry-run)"
    require_market_open("XNYS")
    with db() as conn:
        try:
            with conn:
                conn.execute("INSERT INTO orders (mode, id, detail) VALUES (?, ?, ?)",
                             ("live-us", key, detail))
        except sqlite3.IntegrityError:
            return "오늘 이미 처리됨(중복 주문 방지)"
        fields = dict(act_no=account, fc_sec_trd_nat_cd="200", iem_cd=symbol, orr_qty=qty,
                      fc_orr_uit_pr=price, ahi_nmn_pr_tp_cd="00")
        if side == "buy":
            fields["wtm_cur_knd_cd"] = "1"
        try:
            result = broker.call("/gbstock/order/v1/" + side, fields)
            number_ = (result.get("Output_0") or {}).get("orr_no")
            if not str(number_).isdigit() or int(number_) == 0:
                raise RuntimeError(f"주문번호 없음 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
        except Exception as exc:
            return f"접수 확인 필요! 나무 앱에서 확인하세요 ({exc})"
        with conn:
            conn.execute("UPDATE orders SET result = ? WHERE mode = ? AND id = ?",
                         (f"주문 접수 {number_}", "live-us", key))
        return f"주문 접수 {number_}"


def log_trade(key, side, symbol, name, qty, price, value, status, dry, **context):
    if dry or status.startswith("오늘 이미 처리됨"):
        return
    info = ACCOUNTS[key]
    record_trade(account=key, label=info["label"], mode=info["mode"], side=side, symbol=symbol,
                 name=name, qty=qty, price=price, currency="USD", rsi=round(value, 1),
                 result=status, ok=status.startswith("주문 접수"), **context)


# ---------- 계좌별 실행 ----------
def scan(live, symbol, signal, now, force):
    """매매 종목(symbol)의 시세·호가와, 신호 종목(signal)의 RSI(14)를 구합니다."""
    q = us_quote(live, symbol)
    reason = market_problem(q, now, force)
    if reason:
        raise MarketClosed(f"{symbol}: {reason}")
    sq = q if signal == symbol else us_quote(live, signal)
    reason = market_problem(sq, now, force)
    if reason:
        raise MarketClosed(f"{signal}: {reason}")
    past = us_closes(live, signal, sq["date"], now.strftime("%Y%m%d"))
    return q, rsi(past + [sq["price"]]), rsi(past)   # (시세, 현재 RSI, 전일 마감 RSI)


def load_state():
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return {"sell_signal": data.get("sell_signal"), "armed": bool(data.get("armed")), "peak": data.get("peak"), "since": data.get("since"),
            "kr_pending": bool(data.get("kr_pending")), "kr_since": data.get("kr_since")}


def save_state(state):
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def closed_rsi(live, signal, now, force):
    """신호 종목의 직전 마감까지 일봉 종가 RSI(14). 오늘 진행 중인 봉은 쓰지 않아 장중에 값이 흔들리지 않습니다."""
    q = us_quote(live, signal)
    reason = market_problem(q, now, force)
    if reason:
        raise MarketClosed(f"{signal}: {reason}")
    today = now.strftime("%Y%m%d")
    return rsi(us_closes(live, signal, today, today))


def us_held(broker, account):
    """계좌의 미국 보유 종목 코드 목록."""
    result = api(broker, "/gbstock/inquiry/v1/balance", {
        "act_no": account, "qut_iqr_dit_cd": "1", "fc_sec_trd_nat_cd": "200", "cur_cd": "KRW", "xns_dit_cd": "0"})
    rows = result.get("Output_1")
    if not isinstance(rows, list):
        raise RuntimeError(f"미국 보유 종목 조회 실패 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
    return [str(r.get("iem_cd")) for r in rows if r.get("iem_cd") and number(r.get("cns_bse_bnc_qty")) > 0]


def run_sell(live, broker, key, value, signal, now, force, dry):
    """계좌의 미국 보유 종목 전체를 매수1호가 지정가로 전량 매도합니다."""
    account = check_account(post, LIVE, broker.auth(), key)
    day = now.strftime("%Y%m%d")
    held = us_held(broker, account)
    if not held:
        BRIEF.add(ACCOUNTS[key]["label"], "보유 종목 없음")
        if not dry:
            clear_buy_state(key)
        return ["미국 보유 종목 없음"]
    lines = []
    for symbol in held:
        q = us_quote(live, symbol)
        reason = market_problem(q, now, force)
        if reason:
            raise MarketClosed(f"{symbol}: {reason}")
        price = limit_price(q, "sell")
        qty = int(number(us_amount(broker, account, symbol, "3", price).get("sll_pbl_qty")))
        if qty < 1:
            lines.append(f"{symbol} 매도가능수량 0")
            BRIEF.add(ACCOUNTS[key]["label"], f"{symbol} 매도가능수량 0")
            continue
        detail = f"[live-us] {symbol} 매도 {qty}주 @ ${price:,.2f}"
        status = place(broker, account, "sell", symbol, qty, price,
                       f"auto-{day}-{key}-sell-{symbol}", detail, dry)
        log_trade(key, "sell", symbol, q["name"], qty, price, value, status, dry,
                  signal=signal, signal_day=now.strftime("%Y-%m-%d"),
                  arm=SELL_ARM, trigger=SELL_TRIGGER)
        lines.append(f"{symbol} 매도 {qty}주 @${price:,.2f} ({signal} RSI {value:.1f}) | {status}")
        BRIEF.add(ACCOUNTS[key]["label"], order_line(symbol, qty, f"${price:,.2f}", status))
    if not dry:
        clear_buy_state(key)   # 전량 매도했으니 단계매수를 처음부터 다시 시작
    return lines


def sell_cycle(live, keys, signal, now, force, dry):
    """80 돌파 → 첫 70 이하 하락 시 전량 매도. 고점 기록은 STATE 파일에 저장합니다."""
    value = closed_rsi(live, signal, now, force)
    state = load_state()
    lines = [f"RSI 신호: {signal} {value:.1f} (≥{SELL_ARM:.0f} 고점 기록 → 이후 ≤{SELL_TRIGGER:.0f} 첫 하락 시 전량 매도)"]
    day = now.strftime("%Y-%m-%d")
    BRIEF.sell_signal(signal, value, day, SELL_ARM, SELL_TRIGGER)
    if not state["kr_pending"]:
        state["sell_signal"] = dict(symbol=signal, value=round(value, 1), day=day)
    if not state["armed"]:
        if value >= SELL_ARM:
            state.update(armed=True, peak=round(value, 1), since=now.strftime("%Y-%m-%d"))
            if not dry:
                save_state(state)
            BRIEF.add(None, f"→ {SELL_ARM:.0f} 도달: 고점 기록, {SELL_TRIGGER:.0f} 이하 하락 시 매도")
            lines.append(f"{SELL_ARM:.0f} 돌파 → 고점 기록. 이후 {SELL_TRIGGER:.0f} 이하로 처음 내려오면 보유 전량 매도합니다.")
        else:
            if not dry and not state["kr_pending"]:
                save_state(state)
            BRIEF.add(None, "→ 매도 신호 없음")
            lines.append(f"고점({SELL_ARM:.0f} 돌파) 기록 없음 → 매도 대기 없음")
        return lines
    peak = round(max(float(state.get("peak") or 0), value), 1)
    state["peak"] = peak
    if value > SELL_TRIGGER:
        if not dry:
            save_state(state)
        BRIEF.add(None, f"→ 고점 기록 중(최고 {peak}), {SELL_TRIGGER:.0f} 초과라 보유")
        lines.append(f"고점 기록 중(최고 {peak}, {state.get('since')}부터) · RSI가 {SELL_TRIGGER:.0f} 위라 매도하지 않습니다.")
        return lines
    lines.append(f"고점 기록({state.get('since')}, 최고 {peak}) 후 RSI {value:.1f} ≤ {SELL_TRIGGER:.0f} → 보유 전량 매도")
    BRIEF.add(None, f"→ 고점(최고 {peak}) 후 {SELL_TRIGGER:.0f} 이하: 전량 매도")
    ok = True
    for key in keys:
        lines.append(f"■ {ACCOUNTS[key]['label']}")
        try:
            lines.extend(run_sell(live, live, key, value, signal, now, force, dry))
        except MarketClosed as exc:
            ok = False
            lines.append(str(exc))
            BRIEF.add(ACCOUNTS[key]["label"], f"휴장·장 닫힘 - {exc}")
        except RuntimeError as exc:
            ok = False
            lines.append(f"오류: {exc}")
            BRIEF.add(ACCOUNTS[key]["label"], short_err(exc))
    if ok:
        lines.append("국내 보유분은 다음 한국 개장 후(09:30)에 매도합니다.")
        if not dry:
            state.update(armed=False, kr_pending=True, kr_since=day,
                         sell_signal=dict(symbol=signal, value=round(value, 1), day=day))
            save_state(state)
    else:
        lines.append("일부 실패 → 고점 기록을 유지하고 다음 실행에서 다시 시도합니다.")
        BRIEF.add(None, "일부 실패 → 다음 실행에서 재시도")
        if not dry:
            save_state(state)
    return lines


def load_buy_state():
    """계좌별 단계매수 진행 상태. {계좌키: {"ref": 첫 매수 때 예수금, "done": [끝낸 RSI 기준값], "since": 날짜}}"""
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


def run_buy(live, broker, key, symbols, signal, now, force, dry):
    """QQQ RSI가 전일 대비 30·20·15 아래로 처음 내려올 때마다 첫 매수 때 예수금의 30·30·40%씩 매수합니다."""
    account = check_account(post, LIVE, broker.auth(), key)
    day = now.strftime("%Y%m%d")
    label = ACCOUNTS[key]["label"]
    cash = usd_cash(broker, account)
    state = load_buy_state()
    cycle = state.get(key) or {}
    ref = float(cycle.get("ref") or 0)
    done = [float(x) for x in cycle.get("done") or []]
    lines = [f"달러 예수금 ${cash:,.2f}" + (f" · 단계매수 기준 예수금 ${ref:,.2f}" if ref else " · 단계매수 시작 전")]
    quotes, value, prev = {}, None, None
    for symbol in symbols:
        quotes[symbol], value, prev = scan(live, symbol, signal, now, force)
    if value is None:
        lines.append("감시 종목이 없습니다")
        return lines
    stages = " / ".join(f"{t:.0f}→{p * 100:.0f}%" + ("(완료)" if t in done else "") for t, p in BUY_STAGES)
    lines.append(f"{signal} RSI 전일 {prev:.1f} → 현재 {value:.1f} | 단계: {stages}")
    BRIEF.buy_signal(signal, prev, value)
    due = [(t, p) for t, p in BUY_STAGES if t not in done and prev > t >= value]
    if not due:
        lines.append("단계 매수 없음")
        left = [f"{t:.0f}" for t, _ in BUY_STAGES if t not in done]
        BRIEF.add(label, buy_wait(left) + f" · 예수금 ${cash:,.2f}")
        return lines
    pct = sum(p for _, p in due)
    base = ref or cash   # 처음 매수 때의 예수금이 기준
    budget = min(base * pct, cash)
    names = "·".join(f"{t:.0f}" for t, _ in due)
    lines.append(f"{names} 하향 → 기준 예수금 ${base:,.2f} x {pct * 100:.0f}% = ${base * pct:,.2f} "
                 f"(현재 예수금 한도 ${budget:,.2f})")
    weights = load_weights(symbols)
    total = sum(weights.values())
    accepted = False
    for symbol in symbols:
        q = quotes[symbol]
        per = budget * weights[symbol] / total
        price = limit_price(q, "buy")
        qty = int(per // price)
        if qty >= 1:
            info = us_amount(broker, account, symbol, "2", price)
            # 주문가능수량이 장 상태에 따라 0으로 내려오는 경우가 있어 예수금 기준 최대수량도 함께 봅니다.
            qty = min(qty, int(max(number(info.get("orr_pbl_qty")), number(info.get("max_pbl_qty")))))
        if qty < 1:
            lines.append(f"{symbol} 예산 ${per:,.2f} → 예산/가능수량 부족으로 건너뜀")
            BRIEF.add(label, f"{symbol} {names}단계 예산·가능수량 부족")
            continue
        detail = f"[live-us] {symbol} 매수 {qty}주 @ ${price:,.2f}"
        try:
            status = place(broker, account, "buy", symbol, qty, price,
                           f"auto-{day}-{key}-buy-{symbol}", detail, dry)
        except MarketStatusError as exc:
            lines.append(str(exc))
            BRIEF.add(label, str(exc))
            break
        log_trade(key, "buy", symbol, q["name"], qty, price, value, status, dry,
                  signal=signal, previous_rsi=round(prev, 1), stages=names, budget_ratio=pct)
        lines.append(f"{symbol} 매수 {qty}주 @${price:,.2f} ({signal} RSI {value:.1f}) | {status}")
        BRIEF.add(label, order_line(symbol, qty, f"${price:,.2f}", status, names, pct))
        accepted = accepted or status.startswith("주문 접수")
    if accepted and not dry:
        state[key] = {"ref": round(base, 2), "done": sorted({*done, *(t for t, _ in due)}, reverse=True),
                      "since": cycle.get("since") or now.strftime("%Y-%m-%d")}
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


def write_log(text):
    LOGS.mkdir(exist_ok=True)
    with open(LOGS / f"auto_{datetime.now(KST):%Y%m%d}.log", "a", encoding="utf-8") as log:
        log.write(f"--- {datetime.now(KST):%m-%d %H:%M:%S}{chr(10)}{text}{chr(10)}")


def notify(text, dry, send_kakao, short=None):
    """text(상세)는 콘솔·로그에, short(요약)가 있으면 카카오톡에는 요약만 보냅니다."""
    print(text, flush=True)
    write_log(text)
    if short is not None:
        text = short
        if dry:
            print("\n--- 카카오톡 요약 미리보기 ---\n" + short, flush=True)
    if dry and not send_kakao:
        return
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


def snapshot_assets():
    """실행이 끝날 때 계좌 총자산을 기록합니다(전일 대비 표시용). 실패해도 매매에는 영향이 없습니다."""
    try:
        snapshots.take(force=False)
    except Exception:
        pass


def main():
    atexit.register(snapshot_assets)
    parser = argparse.ArgumentParser(description="RSI(14) 미국주식 자동 매수·매도")
    parser.add_argument("action", choices=("sell", "buy", "arm", "disarm", "status"),
                        help="arm/disarm/status: 고점 기록 수동 설정·해제·확인")
    parser.add_argument("--dry-run", action="store_true", help="주문하지 않고 판단만 출력")
    parser.add_argument("--kakao", action="store_true", help="dry-run에서도 카카오톡 전송")
    parser.add_argument("--force-time", action="store_true", help="전략 실행 시간 검사 생략(장 외 점검은 --dry-run과 함께 사용)")
    parser.add_argument("--accounts", default=",".join(AUTO_ACCOUNTS),
                        help="대상 계좌 번호(1=주계좌, 2=퀀트투자용만 허용)")
    args = parser.parse_args()

    if args.action in ("arm", "disarm", "status"):
        state = load_state()
        if args.action == "arm":
            state.update(armed=True, since=datetime.now(KST).strftime("%Y-%m-%d"))
            save_state(state)
        elif args.action == "disarm":
            state.update(armed=False, kr_pending=False)
            save_state(state)
        print(json.dumps(state, ensure_ascii=False, indent=1))
        return

    now = et_now()
    kst = datetime.now(KST)
    head = heading("미국", args.action, kst, args.dry_run)
    title = (f"[자동매매 {'매도' if args.action == 'sell' else '매수'} "
             f"{kst:%m/%d %H:%M} KST / {now:%H:%M} ET{' DRY-RUN' if args.dry_run else ''}]")
    keys = [k.strip() for k in args.accounts.split(",") if k.strip()]
    problem = require_auto_accounts(keys)
    if problem:
        sys.exit(problem)

    if args.action == "sell" and not SELL_ENABLED:
        # 매도 전략을 중지한 상태입니다. 주문도 알림도 없이 기록만 남깁니다.
        write_log(f"{title} 자동 매도 전략 중지(SELL_ENABLED=False) - 건너뜀")
        print("자동 매도 전략이 중지되어 있어 건너뜀")
        return

    start, end = WINDOWS[args.action]
    in_window = now.weekday() < 5 and start <= (now.hour, now.minute) <= end
    if not args.force_time and not in_window:
        # 서머타임/동절기 두 시각에 모두 예약되어 있으므로 해당하지 않는 실행은 알림 없이 건너뜁니다.
        write_log(f"{title} 실행 구간 아님(ET {now:%a %H:%M}) - 건너뜀")
        print("실행 구간이 아니라 건너뜀")
        return

    try:
        if not (args.force_time and args.dry_run):
            require_market_open("XNYS")
        signal, symbols = load_watchlist()
        if not symbols:
            notify(f"{title}\nwatchlist.json에 감시 종목이 없습니다.", args.dry_run, args.kakao,
                   f"{head}\n오류: watchlist.json에 감시 종목 없음")
            return
        live = Namuh("live")
        signal = signal or symbols[0]
        report = [title, f"기준: {TARGETS[args.action]} | RSI 신호 {signal} → 매매 {', '.join(symbols)}"]
        if args.action == "sell":
            report = [title, f"기준: {TARGETS['sell']} | RSI 신호 {signal} · 대상: 두 계좌의 미국 보유 종목 전체"]
            try:
                report.extend(sell_cycle(live, keys, signal, now, args.force_time, args.dry_run))
            except MarketClosed as exc:
                report.append(str(exc))
                BRIEF.add(None, f"→ 휴장·장 닫힘 ({exc})")
            except RuntimeError as exc:
                report.append(f"오류: {exc}")
                BRIEF.add(None, short_err(exc))
            notify("\n".join(report), args.dry_run, args.kakao, BRIEF.build(head))
            return
        for key in keys:
            report.append(f"■ {ACCOUNTS[key]['label']} ({rule_text(key)})")
            try:
                report.extend(run_buy(live, live, key, symbols, signal, now, args.force_time, args.dry_run))
            except MarketClosed as exc:
                report.append(str(exc))
                BRIEF.add(ACCOUNTS[key]["label"], f"휴장·장 닫힘 ({exc})")
            except RuntimeError as exc:
                report.append(f"오류: {exc}")
                BRIEF.add(ACCOUNTS[key]["label"], short_err(exc))
        notify("\n".join(report), args.dry_run, args.kakao, BRIEF.build(head))
    except MarketClosed as exc:
        notify(f"{title}\n{exc}", args.dry_run, args.kakao, f"{head}\n{exc}")
    except Exception as exc:  # 어떤 실패든 카카오톡으로 알립니다.
        notify(f"{title}\n실행 실패: {type(exc).__name__}: {exc}", args.dry_run, args.kakao,
               f"{head}\n{short_err(exc)}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
