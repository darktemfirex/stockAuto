"""RSI(14) 미국주식 자동 매수·매도 프로그램 (주계좌·퀀트투자용 계좌에 적용).

  python trader.py sell            # 개장 30분 후(10:00 ET) 매도 감시·주문
  python trader.py buy             # 마감 30분 전(15:30 ET) 매수 감시·주문
  python trader.py sell --dry-run  # 주문 없이 판단 결과만 출력

규칙
- 신호: watchlist.json의 signal_symbol(QQQ) 일봉 RSI(14). 매매는 symbols(TQQQ, QLD)로 합니다.
- 매도: 신호 RSI(14)가 계좌별 기준(주계좌 80 초과, 퀀트투자용 80 이상)이면 매매 종목의 매도가능수량 전량을 지정가로 매도.
- 매수: 신호 RSI(14) <= 30 이면 달러 예수금 x BUDGET_RATIO(전량=100%)를 지정가로 매수(종목이 여럿이면 균등 분할).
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
from accounts import (ACCOUNTS, AUTO_ACCOUNTS, RULES, check_account, is_buy, is_sell, record_trade,
                      require_auto_accounts, rule_text)
from kmsg import Brief, short_err, short_status
from stock_auto import LIVE, ROOT, Namuh, kakao, kakao_token, post

KST = timezone(timedelta(hours=9))
RSI_PERIOD = 14
# 계좌별 매수·매도 기준은 accounts.py의 RULES에 있습니다. 아래 값은 퀀트투자용(계좌 2) 기준 참고값입니다.
BUY_MAX = RULES["2"]["buy_max"]      # RSI 이하면 매수
SELL_ENABLED = True   # False로 바꾸면 자동 매도가 전부 멈춥니다
SELL_ARM = 80.0       # 신호 RSI가 이 값 이상이 되면 '고점 도달'로 기록
SELL_TRIGGER = 70.0   # 고점 도달 뒤 신호 RSI가 이 값 이하로 처음 내려오면 보유 종목 전량 매도
BRIEF = Brief()   # 카카오톡으로 보낼 짧은 요약(상세 리포트는 콘솔·로그에만)
STATE = ROOT / "sell_state.json"   # 고점 기록과 국내 매도 대기 상태(두 계좌 공통, 신호가 같으므로)
BUDGET_RATIO = 1.00  # 달러 예수금 대비 1회 총 매수 예산(1.0 = 전량 매수)
MAX_SPREAD = 0.02    # 호가가 현재가에서 이 비율 넘게 벗어나면 현재가 사용
# 실행 허용 구간(미국 동부시간 ET): 개장(09:30) 30분 후 = 10:00, 마감(16:00) 30분 전 = 15:30
WINDOWS = {"sell": ((9, 55), (10, 30)), "buy": ((15, 25), (15, 55))}
TARGETS = {"sell": "개장 30분 후 10:00 ET", "buy": "마감 30분 전 15:30 ET"}
SESSION = (9 * 60 + 30, 16 * 60)   # 정규장(분)
PAUSE = 0.4          # 호출 유량 제한 대응
WATCHLIST = ROOT / "watchlist.json"
DB = ROOT / "orders.sqlite3"
LOGS = ROOT / "logs"


class MarketClosed(RuntimeError):
    pass


def pause():
    time.sleep(PAUSE)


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
    """종목별 매수 비중(상대값). watchlist의 "weights"에 적고, 없는 종목은 1로 봅니다. 예: QQQ 4 : QLD 4 : TQQQ 2 = 40·40·20%."""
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
    result = broker.call(path, fields)
    pause()
    return result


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


def log_trade(key, side, symbol, name, qty, price, value, status, dry):
    if dry or status.startswith("오늘 이미 처리됨"):
        return
    info = ACCOUNTS[key]
    record_trade(account=key, label=info["label"], mode=info["mode"], side=side, symbol=symbol,
                 name=name, qty=qty, price=price, currency="USD", rsi=round(value, 1),
                 result=status, ok=status.startswith("주문 접수"))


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
    closes = us_closes(live, signal, sq["date"], now.strftime("%Y%m%d")) + [sq["price"]]
    return q, rsi(closes)


def load_state():
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return {"armed": bool(data.get("armed")), "peak": data.get("peak"), "since": data.get("since"),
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
        log_trade(key, "sell", symbol, q["name"], qty, price, value, status, dry)
        lines.append(f"{symbol} 매도 {qty}주 @${price:,.2f} ({signal} RSI {value:.1f}) | {status}")
        BRIEF.add(ACCOUNTS[key]["label"], f"{symbol} 매도 {qty}주 ${price:,.2f} {short_status(status)}")
    return lines


def sell_cycle(live, keys, signal, now, force, dry):
    """80 돌파 → 첫 70 이하 하락 시 전량 매도. 고점 기록은 STATE 파일에 저장합니다."""
    value = closed_rsi(live, signal, now, force)
    state = load_state()
    lines = [f"RSI 신호: {signal} {value:.1f} (≥{SELL_ARM:.0f} 고점 기록 → 이후 ≤{SELL_TRIGGER:.0f} 첫 하락 시 전량 매도)"]
    BRIEF.add(None, f"{signal} RSI {value:.1f} (고점 ≥{SELL_ARM:.0f} → 매도 ≤{SELL_TRIGGER:.0f})")
    if not state["armed"]:
        if value >= SELL_ARM:
            state.update(armed=True, peak=round(value, 1), since=now.strftime("%Y-%m-%d"))
            if not dry:
                save_state(state)
            BRIEF.add(None, f"→ {SELL_ARM:.0f} 도달: 고점 기록, {SELL_TRIGGER:.0f} 이하 하락 시 매도")
            lines.append(f"{SELL_ARM:.0f} 돌파 → 고점 기록. 이후 {SELL_TRIGGER:.0f} 이하로 처음 내려오면 보유 전량 매도합니다.")
        else:
            BRIEF.add(None, "→ 매도 대기 없음")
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
            state.update(armed=False, kr_pending=True, kr_since=now.strftime("%Y-%m-%d"))
            save_state(state)
    else:
        lines.append("일부 실패 → 고점 기록을 유지하고 다음 실행에서 다시 시도합니다.")
        BRIEF.add(None, "일부 실패 → 다음 실행에서 재시도")
        if not dry:
            save_state(state)
    return lines


def run_buy(live, broker, key, symbols, signal, now, force, dry):
    account = check_account(post, LIVE, broker.auth(), key)
    day = now.strftime("%Y%m%d")
    cash = usd_cash(broker, account)
    budget = cash * BUDGET_RATIO
    lines, picks, view = [f"달러 예수금 ${cash:,.2f} → 예산 ${budget:,.2f}({int(BUDGET_RATIO * 100)}%)"], [], []
    for symbol in symbols:
        q, value = scan(live, symbol, signal, now, force)
        view.append(f"{signal} {value:.1f}")
        if is_buy(value, key):
            picks.append((symbol, q, value))
    lines.append("RSI: " + ", ".join(view))
    if not BRIEF.common:
        BRIEF.add(None, f"{signal} RSI {value:.1f} (매수 ≤{RULES[key]['buy_max']:.0f})")
    if not picks:
        lines.append("매수 신호 없음")
        BRIEF.add(ACCOUNTS[key]["label"], "매수 신호 없음")
        return lines
    weights = load_weights(symbols)
    total = sum(weights[s] for s, _, _ in picks)
    for symbol, q, value in picks:
        per = budget * weights[symbol] / total   # 비중대로 나눈 이 종목의 예산
        lines.append(f"{symbol} 비중 {weights[symbol] / total * 100:.0f}% → 예산 ${per:,.2f}")
        price = limit_price(q, "buy")
        qty = int(per // price)
        if qty >= 1:
            info = us_amount(broker, account, symbol, "2", price)
            # 주문가능수량이 장 상태에 따라 0으로 내려오는 경우가 있어 예수금 기준 최대수량도 함께 봅니다.
            qty = min(qty, int(max(number(info.get("orr_pbl_qty")), number(info.get("max_pbl_qty")))))
        if qty < 1:
            lines.append(f"{symbol} 매수 신호({signal} RSI {value:.1f}), 예산/가능수량 부족으로 건너뜀")
            BRIEF.add(ACCOUNTS[key]["label"], f"{symbol} 예산·가능수량 부족")
            continue
        detail = f"[live-us] {symbol} 매수 {qty}주 @ ${price:,.2f}"
        status = place(broker, account, "buy", symbol, qty, price,
                       f"auto-{day}-{key}-buy-{symbol}", detail, dry)
        log_trade(key, "buy", symbol, q["name"], qty, price, value, status, dry)
        lines.append(f"{symbol} 매수 {qty}주 @${price:,.2f} ({signal} RSI {value:.1f}) | {status}")
        BRIEF.add(ACCOUNTS[key]["label"], f"{symbol} 매수 {qty}주 ${price:,.2f} {short_status(status)}")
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
    parser.add_argument("--force-time", action="store_true", help="시간·장 상태 검사 생략(점검용)")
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
    head = f"[미국 {'매도' if args.action == 'sell' else '매수'}] {kst:%m/%d %H:%M}{' DRY-RUN' if args.dry_run else ''}"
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
    except Exception as exc:  # 어떤 실패든 카카오톡으로 알립니다.
        notify(f"{title}\n실행 실패: {type(exc).__name__}: {exc}", args.dry_run, args.kakao,
               f"{head}\n{short_err(exc)}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
