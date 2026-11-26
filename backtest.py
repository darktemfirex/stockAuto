"""RSI(14) 백테스트: 분할(30%) vs 전량 매수·매도 (QLD).

  python backtest.py [--symbol QLD] [--signal QQQ] [--start 20260101] [--end 20261125] [--capital 10000000]
                     [--fee 0.0025] [--exec next-open|close]

가정: 일봉 종가 RSI(14, Wilder)로 신호를 판단합니다.
  --exec close      신호가 난 날 종가에 체결
  --exec next-open  신호 다음 거래일 시가에 체결(마지막 날 신호는 체결 없음)
수수료는 매수·매도 각각 --fee 비율(기본 0.25%), 세금·슬리피지 제외, 원화 자본은 고정 환율로
달러 환산(환율 변동 제외), 주식은 정수 주만 거래합니다.
"""
import argparse
import time
from datetime import datetime, timedelta

from stock_auto import Namuh

BUY_MAX, SELL_MIN, RATIO, FX = 30.0, 70.0, 0.30, 1340.0


def fetch(symbol, end):
    live = Namuh("live")
    result = live.call("/gbstock/quote/v1/period", {
        "iem_cd": symbol, "end_dt": end, "count": "400", "maxavg": "5", "gubun": "3",
        "xtick": "0001", "today_cls": "0", "market_cls": "1"})
    time.sleep(0.4)
    bars = result.get("Output_1")
    if not isinstance(bars, list) or not bars:
        raise SystemExit(f"일봉 조회 실패 ({result.get('rsp_cd')} {result.get('rsp_msg')})")
    rows = sorted((b["trade_date"], float(b["open_prc"]), float(b["close_prc"])) for b in bars
                  if float(b.get("close_prc") or 0) > 0 and float(b.get("open_prc") or 0) > 0)
    return rows


def rsi_series(closes, period=14):
    out = [None] * len(closes)
    if len(closes) <= period:
        return out
    deltas = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(max(d, 0) for d in deltas[:period]) / period
    loss = sum(max(-d, 0) for d in deltas[:period]) / period

    def value():
        return 100.0 if loss == 0 and gain > 0 else 50.0 if loss == 0 else 100 - 100 / (1 + gain / loss)

    out[period] = value()
    for i, d in enumerate(deltas[period:], start=period + 1):
        gain = (gain * (period - 1) + max(d, 0)) / period
        loss = (loss * (period - 1) + max(-d, 0)) / period
        out[i] = value()
    return out


def simulate(rows, rsis, start, capital, split, fee, mode):
    """mode: 'close' = 신호일 종가 체결, 'next-open' = 다음 거래일 시가 체결."""
    cash, shares, trades, peak, mdd, paid = capital, 0, [], capital, 0.0, 0.0
    pending = None   # 전날 신호 (next-open)

    def buy(day, price, value):
        nonlocal cash, shares, paid
        qty = int((cash * RATIO if split else cash) // (price * (1 + fee)))
        if qty >= 1:
            cost = qty * price
            cash -= cost * (1 + fee)
            paid += cost * fee
            shares += qty
            trades.append((day, "매수", qty, price, value))

    def sell(day, price, value):
        nonlocal cash, shares, paid
        if shares <= 0:
            return
        qty = max(1, int(shares * RATIO)) if split else shares
        proceeds = qty * price
        cash += proceeds * (1 - fee)
        paid += proceeds * fee
        shares -= qty
        trades.append((day, "매도", qty, price, value))

    for (day, open_, close), value in zip(rows, rsis):
        if day >= start:
            if mode == "next-open" and pending:
                (buy if pending[0] == "buy" else sell)(day, open_, pending[1])
                pending = None
            if value is not None:
                side = "buy" if value <= BUY_MAX else "sell" if value >= SELL_MIN else None
                if side and mode == "close":
                    (buy if side == "buy" else sell)(day, close, value)
                elif side:
                    pending = (side, value)
            equity = cash + shares * close
            peak = max(peak, equity)
            mdd = min(mdd, equity / peak - 1)
    last = rows[-1][2]
    final = cash + shares * last
    return dict(final=final, ret=final / capital - 1, mdd=mdd, trades=trades, cash=cash,
                shares=shares, fees=paid, unfilled=pending)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol", default="QLD", help="매매 종목")
    parser.add_argument("--signal", default=None, help="RSI 신호 종목(기본: 매매 종목과 동일)")
    parser.add_argument("--start", default="20260101")
    parser.add_argument("--end", default=(datetime.now() - timedelta(days=1)).strftime("%Y%m%d"))
    parser.add_argument("--capital", type=int, default=10_000_000)
    parser.add_argument("--fee", type=float, default=0.0025)
    parser.add_argument("--exec", dest="mode", choices=("close", "next-open"), default=None,
                        help="지정하지 않으면 두 방식을 모두 출력")
    parser.add_argument("--trades", action="store_true", help="거래 내역 출력")
    args = parser.parse_args()

    rows = [r for r in fetch(args.symbol, args.end) if r[0] <= args.end]
    signal = args.signal or args.symbol
    if signal == args.symbol:
        rsis = rsi_series([c for _, _, c in rows])
    else:
        sig_rows = [r for r in fetch(signal, args.end) if r[0] <= args.end]
        by_date = dict(zip((d for d, _, _ in sig_rows), rsi_series([c for _, _, c in sig_rows])))
        rsis = [by_date.get(d) for d, _, _ in rows]
    capital = args.capital / FX
    first = next(i for i, r in enumerate(rows) if r[0] >= args.start)
    print(f"매매 {args.symbol} / RSI 신호 {signal}, 일봉 {len(rows)}개, 백테스트 {rows[first][0]}~{rows[-1][0]} ({len(rows) - first}거래일), "
          f"자본 {args.capital:,}원 = ${capital:,.2f} (환율 {FX:,.0f} 고정), 수수료 편도 {args.fee * 100:.2f}%")
    scenarios = [("종가 체결 · 수수료 없음", "close", 0.0), ("종가 체결 · 수수료 반영", "close", args.fee),
                 ("다음날 시가 · 수수료 없음", "next-open", 0.0), ("다음날 시가 · 수수료 반영", "next-open", args.fee)]
    if args.mode:
        scenarios = [s for s in scenarios if s[1] == args.mode]
    for label, mode, fee in scenarios:
        print(f"\n=== {label} ===")
        for name, split in (("분할", True), ("전량", False)):
            r = simulate(rows, rsis, args.start, capital, split, fee, mode)
            note = f" | 미체결 신호 {r['unfilled'][0]}" if r["unfilled"] else ""
            print(f"[{name}] 최종 {r['final'] * FX:,.0f}원 | 수익률 {r['ret'] * 100:+.2f}% | 최대낙폭 {r['mdd'] * 100:.2f}% | "
                  f"거래 {len(r['trades'])}회 | 수수료 {r['fees'] * FX:,.0f}원 | 보유 {r['shares']}주 + 현금 ${r['cash']:,.2f}{note}")
            if args.trades:
                for day, side, qty, price, value in r["trades"]:
                    print(f"   {day} {side} {qty}주 @ ${price:,.2f} (신호 RSI {value:.1f})")
    hold_qty = int(capital // rows[first][2])
    hold = capital - hold_qty * rows[first][2] + hold_qty * rows[-1][2]
    print(f"\n[참고: 첫날 종가 전량 매수 후 보유, 수수료 제외] 수익률 {(hold / capital - 1) * 100:+.2f}%")


if __name__ == "__main__":
    main()
