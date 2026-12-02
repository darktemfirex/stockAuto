"""국내 ETF(기본 ACE 코스피 305050) 백테스트: 미국 QQQ 신호(현재 운용 방식)로 매매했을 때의 성과. 조회 전용입니다.

  python kr_backtest.py [--code 305050] [--signal QQQ] [--start 20250101] [--end 20261201] [--trades]

가정
- 신호: 미국 QQQ 일봉. 한국 거래일 D의 신호는 D 이전 마지막 미국 거래일 종가(한국 15:20에는 직전 미국장이 마감된 상태).
- 체결: close = 한국 D 종가(실제는 15:20 현재가), next-open = D+1 시가. 수수료 편도 --fee(기본 0.25%, 국내 ETF 실제 비용은 더 낮을 수 있음).
- 원화 자본 그대로 정수 주만 거래, 세금·슬리피지 제외. 전량 매수·전량 매도.
"""
import argparse
import time
from datetime import datetime, timedelta

from macd_backtest import fetch_long, macd_line, run
from backtest import rsi_series
from stock_auto import Namuh


def fetch_kr_long(code, end, start, warmup_days=0):
    """국내 일봉(시가·종가). 한 번에 100봉이라 과거로 이어 받습니다. 오래된 순으로 (날짜, 시가, 종가)."""
    live = Namuh("live")
    need = (datetime.strptime(start, "%Y%m%d") - timedelta(days=warmup_days)).strftime("%Y%m%d")
    rows, cursor = {}, end
    for _ in range(12):
        result = live.call("/krstock/quote/v1/period", {
            "market_cd": "KRX", "iem_cd": code, "edate": cursor, "array_cnt": "100", "gubun": "1", "view_main_yn": "Y"})
        time.sleep(0.4)
        bars = result.get("Output_1")
        if not isinstance(bars, list) or not bars:
            break
        before = len(rows)
        for b in bars:
            close, open_ = float(b.get("stck_prpr") or 0), float(b.get("stck_oprc") or 0)
            if close > 0:
                rows[b["bsop_date"]] = (b["bsop_date"], open_ or close, close)
        oldest = min(b["bsop_date"] for b in bars)
        if oldest <= need or len(rows) == before:
            break
        cursor = (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
    return [rows[d] for d in sorted(rows)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--code", default="305050")
    parser.add_argument("--signal", default="QQQ")
    parser.add_argument("--start", default="20250101")
    parser.add_argument("--end", default=(datetime.now() - timedelta(days=1)).strftime("%Y%m%d"))
    parser.add_argument("--capital", type=int, default=10_000_000)
    parser.add_argument("--fee", type=float, default=0.0025)
    parser.add_argument("--level", type=float, default=-10.0, help="MACD 규칙 매수 기준값(QQQ MACD선)")
    parser.add_argument("--trades", action="store_true")
    args = parser.parse_args()

    rows = fetch_kr_long(args.code, args.end, args.start)
    sig = fetch_long(args.signal, args.end, args.start)
    if not rows:
        raise SystemExit("국내 일봉을 받지 못했습니다.")
    sig_dates = [d for d, _, _ in sig]
    sig_closes = [c for _, _, c in sig]
    macd_by, rsi_by = dict(zip(sig_dates, macd_line(sig_closes))), dict(zip(sig_dates, rsi_series(sig_closes)))

    def latest_before(day, table):
        """day 이전(당일 제외) 마지막 미국 거래일 값."""
        past = [d for d in sig_dates if d < day]
        return table.get(past[-1]) if past else None

    macd = [latest_before(d, macd_by) for d, _, _ in rows]
    rsis = [latest_before(d, rsi_by) for d, _, _ in rows]
    macd = [m if m is not None else 0.0 for m in macd]
    rsis = [v if v is not None else 50.0 for v in rsis]
    first = next(i for i, r in enumerate(rows) if r[0] >= args.start)
    jumps = [(rows[i][0], rows[i][2] / rows[i - 1][2] - 1) for i in range(1, len(rows)) if abs(rows[i][2] / rows[i - 1][2] - 1) > 0.12]
    print(f"{args.code} 일봉 {len(rows)}개, 백테스트 {rows[first][0]}~{rows[-1][0]} ({len(rows) - first}거래일), 신호 {args.signal}, "
          f"자본 {args.capital:,}원, 수수료 편도 {args.fee * 100:.2f}%")
    print(f"가격: 시작 {rows[first][2]:,.0f}원 → 끝 {rows[-1][2]:,.0f}원 ({(rows[-1][2] / rows[first][2] - 1) * 100:+.1f}%)"
          + (f" · 하루 12% 넘는 변동 {len(jumps)}건: " + ", ".join(f"{d} {j * 100:+.0f}%" for d, j in jumps[:5]) if jumps else ""))
    qty = int(args.capital // rows[first][2])
    hold = args.capital - qty * rows[first][2] + qty * rows[-1][2]
    peak = args.capital
    mdd = 0.0
    for d, _, c in rows[first:]:
        eq = args.capital - qty * rows[first][2] + qty * c
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
    print(f"[참고] 첫날 종가 전량 매수 후 보유(수수료 제외): {(hold / args.capital - 1) * 100:+.2f}% (최대낙폭 {mdd * 100:.1f}%)")
    strategies = (
        (f"MACD 규칙A(QQQ MACD ≤ {args.level:g} 매수 → 0 돌파 후 0 이하 매도)", macd, "A", args.level),
        ("MACD 0선 교차(참고)", macd, "B", 0.0),
        ("RSI 현재 운용(QQQ ≤30 매수, 80 돌파 후 70 이하 매도)", rsis, "R", 30.0),
    )
    for label, mode in (("종가 체결 · 수수료 반영", "close"), ("다음날 시가 · 수수료 반영", "next-open")):
        print(f"\n=== {label} ===")
        for name, series, rule, level in strategies:
            r = run(rows, series, args.start, args.capital, args.fee, mode, rule, level)
            print(f"[{name}] 최종 {r['final']:,.0f}원 | 수익률 {r['ret'] * 100:+.2f}% | 최대낙폭 {r['mdd'] * 100:.2f}% | "
                  f"거래 {len(r['trades'])}회 | 수수료 {r['fees']:,.0f}원 | 보유 {r['shares']}주")
            if args.trades:
                for day, side, q, price, m in r["trades"]:
                    print(f"   {day} {side} {q}주 @ {price:,.0f}원 (신호 {m:+.2f})")


if __name__ == "__main__":
    main()
