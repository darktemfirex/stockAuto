"""MACD(12,26,9) 백테스트: backtest.py(RSI)와 같은 조건(자본·수수료·체결 방식·기간)으로 비교합니다.

  python macd_backtest.py [--symbol QLD] [--signal QQQ] [--start 20260101] [--end 20261201] [--trades]

규칙 A(요청한 규칙): 보유 없음이고 MACD선 < 0 이면 전량 매수. 보유 중 MACD선이 0 이상으로 처음 올라선(돌파) 뒤,
        다시 0 아래로 내려가면 전량 매도. 매도 뒤 MACD선 < 0 이면 다음 봉에서 다시 매수.
규칙 B(참고): 0선 상향 돌파 시 전량 매수, 0선 하향 돌파 시 전량 매도.
RSI(참고): backtest.py와 같은 RSI(14) <= 30 전량 매수 / >= 70 전량 매도.
MACD선 = EMA12 - EMA26 (신호 종목 종가, 시그널 9는 히스토그램 참고용). 조회 전용입니다.
"""
import argparse
from datetime import datetime, timedelta

import backtest as bt
from backtest import FX, fetch, rsi_series, simulate


def fetch_long(symbol, end, start, warmup_days=260):
    """backtest.fetch는 한 번에 최대 400봉이라, 더 오래된 봉을 이어서 받아 start 전 warmup 기간까지 채웁니다."""
    need = (datetime.strptime(start, "%Y%m%d") - timedelta(days=warmup_days)).strftime("%Y%m%d")
    rows = {}
    cursor = end
    for _ in range(6):
        batch = [r for r in fetch(symbol, cursor) if r[0] <= cursor]
        if not batch:
            break
        before = len(rows)
        for r in batch:
            rows[r[0]] = r
        oldest = min(r[0] for r in batch)
        if oldest <= need or len(rows) == before:
            break
        cursor = (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
    return [rows[d] for d in sorted(rows)]


def ema(values, n):
    k, out, prev = 2 / (n + 1), [], None
    for v in values:
        prev = v if prev is None else v * k + prev * (1 - k)
        out.append(prev)
    return out


def macd_line(closes):
    return [a - b for a, b in zip(ema(closes, 12), ema(closes, 26))]


def run(rows, macd, start, capital, fee, mode, rule, level=0.0):
    cash, shares, trades, peak, mdd, paid, armed, pending = capital, 0, [], capital, 0.0, 0.0, False, None
    prev_m = None

    def fill(day, price, side, m):
        nonlocal cash, shares, paid, armed
        if side == "buy":
            qty = int(cash // (price * (1 + fee)))
            if qty >= 1:
                cost = qty * price
                cash -= cost * (1 + fee)
                paid += cost * fee
                shares += qty
                armed = False
                trades.append((day, "매수", qty, price, m))
        elif shares > 0:
            proceeds = shares * price
            cash += proceeds * (1 - fee)
            paid += proceeds * fee
            trades.append((day, "매도", shares, price, m))
            shares = 0
            armed = False

    for (day, open_, close), m in zip(rows, macd):
        if day >= start:
            if mode == "next-open" and pending:
                fill(day, open_, pending[0], pending[1])
                pending = None
            side = None
            if pending is None:
                held = shares > 0
                if rule == "A":
                    if not held and m <= level:   # level 기본 0: 0 이하에서 매수, -10 등으로 바꾸면 그 값 이하에서만 매수
                        side = "buy"
                    elif held:
                        if m >= 0:
                            armed = True
                        elif armed:
                            side = "sell"
                elif rule == "R":   # 현재 운용 규칙: m은 RSI
                    if not held and m <= level:
                        side = "buy"
                    elif held:
                        if m >= 80:
                            armed = True
                        elif armed and m <= 70:
                            side = "sell"
                else:   # B: 0선 교차
                    if prev_m is not None:
                        if not held and prev_m <= 0 < m:
                            side = "buy"
                        elif held and prev_m >= 0 > m:
                            side = "sell"
            if side:
                if mode == "close":
                    fill(day, close, side, m)
                else:
                    pending = (side, m)
            equity = cash + shares * close
            peak = max(peak, equity)
            mdd = min(mdd, equity / peak - 1)
        prev_m = m
    final = cash + shares * rows[-1][2]
    return dict(final=final, ret=final / capital - 1, mdd=mdd, trades=trades, shares=shares, cash=cash, fees=paid)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol", default="QLD")
    parser.add_argument("--signal", default="QQQ")
    parser.add_argument("--start", default="20260101")
    parser.add_argument("--end", default=(datetime.now() - timedelta(days=1)).strftime("%Y%m%d"))
    parser.add_argument("--capital", type=int, default=10_000_000)
    parser.add_argument("--fee", type=float, default=0.0025)
    parser.add_argument("--trades", action="store_true")
    parser.add_argument("--sensitivity", action="store_true", help="MACD 규칙A 매수 기준값별 결과(종가 체결)도 출력")
    parser.add_argument("--level", type=float, default=0.0, help="규칙A 매수 기준: MACD선이 이 값 이하일 때만 매수(기본 0)")
    args = parser.parse_args()

    rows = fetch_long(args.symbol, args.end, args.start)
    sig = fetch_long(args.signal, args.end, args.start)
    sig_macd = dict(zip((d for d, _, _ in sig), macd_line([c for _, _, c in sig])))
    sig_rsi = dict(zip((d for d, _, _ in sig), rsi_series([c for _, _, c in sig])))
    macd = [sig_macd.get(d, 0.0) for d, _, _ in rows]
    rsis = [sig_rsi.get(d) for d, _, _ in rows]
    capital = args.capital / FX
    first = next(i for i, r in enumerate(rows) if r[0] >= args.start)
    print(f"매매 {args.symbol} / 신호 {args.signal}, 백테스트 {rows[first][0]}~{rows[-1][0]} ({len(rows) - first}거래일), "
          f"자본 {args.capital:,}원, 환율 {FX:,.0f} 고정, 수수료 편도 {args.fee * 100:.2f}%")
    window = [m for (d, _, _), m in zip(rows, macd) if d >= args.start]
    dates = [d for (d, _, _), m in zip(rows, macd) if d >= args.start and m <= args.level]
    print(f"[MACD선 범위] 최저 {min(window):+.2f} / 최고 {max(window):+.2f} · {args.level:g} 이하인 날 {len(dates)}일"
          + (f" (첫날 {dates[0]})" if dates else ""))
    hold_qty = int(capital // rows[first][2])
    hold = capital - hold_qty * rows[first][2] + hold_qty * rows[-1][2]
    print(f"[참고] 첫날 종가 전량 매수 후 보유(수수료 제외): {(hold / capital - 1) * 100:+.2f}%")
    if args.sensitivity:
        print("\n=== MACD 규칙A 매수 기준값별 (종가 체결 · 수수료 반영) ===")
        for lv in (0, -2, -5, -8, -10, -12, -15):
            r = run(rows, macd, args.start, capital, args.fee, "close", "A", float(lv))
            print(f"  ≤ {lv:>3}: 수익률 {r['ret'] * 100:+7.2f}% | 최대낙폭 {r['mdd'] * 100:6.2f}% | 거래 {len(r['trades'])}회 | 보유 {r['shares']}주")
    for label, mode, fee in (("종가 체결 · 수수료 반영", "close", args.fee), ("다음날 시가 · 수수료 반영", "next-open", args.fee)):
        print(f"\n=== {label} ===")
        for name, rule in ((f"MACD 규칙A(MACD ≤ {args.level:g} 매수 → 0 돌파 후 0 이하 매도)", "A"), ("MACD 규칙B(0선 상향 매수/하향 매도)", "B")):
            r = run(rows, macd, args.start, capital, fee, mode, rule, args.level)
            print(f"[{name}] 최종 {r['final'] * FX:,.0f}원 | 수익률 {r['ret'] * 100:+.2f}% | 최대낙폭 {r['mdd'] * 100:.2f}% | "
                  f"거래 {len(r['trades'])}회 | 수수료 {r['fees'] * FX:,.0f}원 | 보유 {r['shares']}주")
            if args.trades:
                for day, side, qty, price, m in r["trades"]:
                    print(f"   {day} {side} {qty}주 @ ${price:,.2f} (MACD {m:+.2f})")
        rsi_in = [v if v is not None else 50.0 for v in rsis]
        r = run(rows, rsi_in, args.start, capital, fee, mode, "R", 30.0)
        print(f"[RSI 현재 운용(≤30 매수, 80 돌파 후 70 이하 매도)] 최종 {r['final'] * FX:,.0f}원 | 수익률 {r['ret'] * 100:+.2f}% | "
              f"최대낙폭 {r['mdd'] * 100:.2f}% | 거래 {len(r['trades'])}회 | 보유 {r['shares']}주")
        if args.trades:
            for day, side, qty, price, m in r["trades"]:
                print(f"   {day} {side} {qty}주 @ ${price:,.2f} (RSI {m:.1f})")
        for sell_at in (80.0, 70.0):
            bt.SELL_MIN = sell_at   # backtest.simulate가 읽는 RSI 매도 기준
            r = simulate(rows, rsis, args.start, capital, False, fee, mode)
            print(f"[RSI(14) 30/{sell_at:.0f} 전량] 최종 {r['final'] * FX:,.0f}원 | 수익률 {r['ret'] * 100:+.2f}% | "
                  f"최대낙폭 {r['mdd'] * 100:.2f}% | 거래 {len(r['trades'])}회 | 보유 {r['shares']}주")
            if args.trades:
                for day, side, qty, price, value in r["trades"]:
                    print(f"   {day} {side} {qty}주 @ ${price:,.2f} (RSI {value:.1f})")


if __name__ == "__main__":
    main()
