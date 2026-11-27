"""계좌 구분. 계좌번호는 .env의 NHPLUG_ACCOUNT1~3에서 읽습니다."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

HISTORY = Path(__file__).resolve().parent / "trade_history.jsonl"

# key: 화면/명령에서 쓰는 번호
ACCOUNTS = {
    "1": dict(env="NHPLUG_ACCOUNT1", label="주계좌", mode="live", auto=False),
    "2": dict(env="NHPLUG_ACCOUNT2", label="퀀트투자용", mode="live", auto=True),
}

# 자동매매(주문)는 이 계좌에만 허용합니다. 다른 계좌 번호는 어떤 옵션으로도 주문하지 못합니다.
AUTO_ACCOUNT = "2"   # NHPLUG_ACCOUNT2 (퀀트투자용)


def require_auto_accounts(keys):
    """자동매매 대상 계좌가 AUTO_ACCOUNT(NHPLUG_ACCOUNT2) 하나뿐인지 확인합니다. 아니면 종료 메시지를 돌려줍니다."""
    if not keys or any(key != AUTO_ACCOUNT for key in keys):
        return f"자동매매는 계좌 {AUTO_ACCOUNT}(NHPLUG_ACCOUNT2, {ACCOUNTS[AUTO_ACCOUNT]['label']})에만 적용할 수 있습니다."
    return None


def account_no(key):
    value = os.environ.get(ACCOUNTS[key]["env"], "").strip()
    if not value:
        raise RuntimeError(f"환경 변수 {ACCOUNTS[key]['env']}을 .env에 설정하세요.")
    return value


def check_account(post, live_url, token, key):
    """/n2/acctinfo로 계좌번호가 해당 환경(실/모의)의 계좌인지 확인하고 번호를 돌려줍니다."""
    number = account_no(key)
    types = {"03"} if ACCOUNTS[key]["mode"] == "mock" else {"01", "02"}
    result = post(live_url + "/n2/acctinfo", token=token, data={"Input_0": {}})
    if not any(row.get("acct_no") == number and row.get("acct_type") in types
               for row in result.get("Output_0") or []):
        raise RuntimeError(f"{ACCOUNTS[key]['label']}({ACCOUNTS[key]['env']})가 "
                           "해당 환경의 나무 계좌와 일치하지 않습니다.")
    return number


def record_trade(**row):
    """자동매매 주문 1건을 trade_history.jsonl에 한 줄(JSON)로 추가합니다."""
    row["time"] = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M:%S")
    with open(HISTORY, "a", encoding="utf-8") as file:
        file.write(json.dumps(row, ensure_ascii=False) + chr(10))


def read_trades():
    """이력 목록(최신순). 파일이 없으면 빈 목록, 깨진 줄은 건너뜁니다."""
    if not HISTORY.is_file():
        return []
    rows = []
    for line in HISTORY.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows[::-1]
