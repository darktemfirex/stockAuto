"""계좌 총자산 일별 기록(전일 대비 표시용). 읽기 전용 API만 사용합니다.

  python snapshots.py     # 모든 계좌의 총자산을 지금 기록하고 출력

화면을 열 때와 자동매매(trader.py)가 실행될 때도 자동으로 기록합니다.
총자산 = 국내 총자산(외화 예수금 포함) + 미국 주식 평가금액(원화). 파일: asset_history.jsonl
"""
import json
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILE = ROOT / "asset_history.jsonl"
KST = timezone(timedelta(hours=9))
MIN_GAP = 600   # 같은 계좌는 10분 안에 다시 기록하지 않습니다


def _rows():
    if not FILE.is_file():
        return []
    rows = []
    for line in FILE.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def record(account, total, domestic, overseas, force=False):
    mine = [r for r in _rows() if r.get("account") == account]
    if mine and not force and time.time() - mine[-1].get("ts", 0) < MIN_GAP:
        return False
    now = datetime.now(KST)
    with open(FILE, "a", encoding="utf-8") as file:
        file.write(json.dumps(dict(account=account, date=now.strftime("%Y-%m-%d"), time=now.strftime("%H:%M:%S"),
                                   ts=time.time(), total=round(total), domestic=round(domestic),
                                   overseas=round(overseas)), ensure_ascii=False) + chr(10))
    return True


def asset_trend(accounts):
    """최근 기록일 기준 1년 이내의 일별 총자산. 전체계좌는 공통 기록일만 합산합니다."""
    by_day = {}
    for row in _rows():
        if not isinstance(row, dict) or row.get("account") not in accounts:
            continue
        try:
            day = date.fromisoformat(row["date"])
            total = int(row["total"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        # 기록은 추가 순서로 저장되므로 같은 날 마지막 조회를 사용합니다.
        by_day.setdefault(day, {})[row["account"]] = total
    days = sorted(day for day, values in by_day.items() if all(key in values for key in accounts))
    if not days:
        return None
    end = days[-1]
    cutoff = end.replace(year=end.year - 1, day=28 if (end.month, end.day) == (2, 29) else end.day)
    days = [day for day in days if day > cutoff]
    totals = [sum(by_day[day][key] for key in accounts) for day in days]
    low, high = min(totals), max(totals)
    span = (end - days[0]).days
    points = [[round(600 * (day - days[0]).days / span, 2) if span else 300,
               round(120 * (high - value) / (high - low), 2) if high != low else 60]
              for day, value in zip(days, totals)]
    return dict(start=days[0].isoformat(), end=end.isoformat(), first=totals[0], last=totals[-1],
                low=low, high=high, points=points)


def previous(account):
    """오늘(KST) 이전 날짜 중 가장 최근 기록. 없으면 None."""
    today = datetime.now(KST).strftime("%Y-%m-%d")
    older = [r for r in _rows() if r.get("account") == account and r.get("date", "") < today]
    return older[-1] if older else None


HOLD_FILE = ROOT / "holdings_history.jsonl"   # 종목별 보유 수량 기록(오늘 매수분 계산용)


def _hold_rows(account):
    if not HOLD_FILE.is_file():
        return []
    rows = []
    for line in HOLD_FILE.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("account") == account:
            rows.append(row)
    return rows


def record_holdings(account, qtys):
    """종목별 보유 수량({'kr:005930': 10, 'us:QQQ': 3})을 기록합니다. 직전 기록과 같으면 건너뜁니다."""
    qtys = {k: v for k, v in qtys.items() if v}
    rows = _hold_rows(account)
    if rows and rows[-1].get("qtys") == qtys and rows[-1].get("date") == datetime.now(KST).strftime("%Y-%m-%d"):
        return False
    now = datetime.now(KST)
    with open(HOLD_FILE, "a", encoding="utf-8") as file:
        file.write(json.dumps(dict(account=account, date=now.strftime("%Y-%m-%d"), time=now.strftime("%H:%M:%S"),
                                   qtys=qtys), ensure_ascii=False) + chr(10))
    return True


def previous_qtys(account):
    """오늘(KST) 이전 가장 최근 날짜의 마지막 보유 수량 기록. 기록이 없으면 None(= 오늘 매수분을 알 수 없음)."""
    today = datetime.now(KST).strftime("%Y-%m-%d")
    older = [r for r in _hold_rows(account) if r.get("date", "") < today]
    return older[-1].get("qtys") or {} if older else None


def take(force=True):
    """모든 계좌의 총자산을 조회해 기록합니다. 계좌별 결과 문장 목록을 돌려줍니다."""
    from accounts import ACCOUNTS, check_account
    from stock_auto import LIVE, Namuh, post
    lines = []
    for key, info in ACCOUNTS.items():
        try:
            broker = Namuh(info["mode"])
            account = check_account(post, LIVE, broker.auth(), key)
            time.sleep(0.4)
            domestic = broker.call("/krstock/inquiry/v1/balance", {
                "act_no": account, "bnc_bse_cd": "5", "ltg_aot_dit_cd": "1", "aet_bse": "1",
                "qut_dit_cd": "KRX", "aly_qut_cd": "1"}).get("Output_0") or {}
            time.sleep(0.4)
            overseas = broker.call("/gbstock/inquiry/v1/balance", {
                "act_no": account, "qut_iqr_dit_cd": "1", "fc_sec_trd_nat_cd": "200",
                "cur_cd": "KRW", "xns_dit_cd": "0"}).get("Output_0") or {}
            time.sleep(0.4)
            dom, ovs = float(domestic.get("tot_aet_amt") or 0), float(overseas.get("eal_amt_sum") or 0)
            saved = record(key, dom + ovs, dom, ovs, force)
            lines.append(f"{info['label']}: 총자산 {dom + ovs:,.0f}원 ({'기록' if saved else '최근 기록 있음'})")
        except Exception as exc:   # 기록 실패가 다른 동작을 막지 않게 합니다
            lines.append(f"{info['label']}: 기록 실패 ({type(exc).__name__})")
    return lines


if __name__ == "__main__":
    print("\n".join(take()))
