import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from contextlib import closing
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent
LIVE = "https://api.nhplug.com:8443"
MOCK = "https://moapi.nhplug.com:8443"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


RATE_DB = ROOT / "nh_rate.sqlite3"
BACKOFF = (2, 4, 8)


def wait_for_slot():
    # 웹 서버와 예약 작업이 같은 DB에서 다음 호출 시각을 공유합니다.
    with closing(sqlite3.connect(RATE_DB, timeout=60)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS rate (id INTEGER PRIMARY KEY, last REAL)")
        row = db.execute("SELECT last FROM rate WHERE id=1").fetchone()
        if row:
            delay = row[0] + 1 - time.monotonic()
            if delay > 0:
                time.sleep(min(delay, 1))  # 재부팅 시 이전 monotonic 값은 무효
        db.execute("INSERT OR REPLACE INTO rate VALUES (1, ?)", (time.monotonic(),))


def log_api_error(path, message):
    try:
        folder = ROOT / "logs"
        folder.mkdir(exist_ok=True)
        with (folder / "nh_api.log").open("a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {path} {message}\n")
    except OSError:
        pass  # 로그 실패가 주문 응답을 가리지 않도록 합니다.


def post(url, *, data=None, token=None, form=False, headers=None, include_headers=False):
    options = dict(data=data, form=form, headers=headers, include_headers=include_headers)
    if not url.startswith((LIVE + "/", MOCK + "/")):
        return _post_once(url, token=token, **options)
    path = urlsplit(url).path  # 토큰 발급 URL의 키와 시크릿은 기록하지 않습니다.
    # 주문과 미분류 API는 토큰 만료 시에도 재전송하지 않습니다.
    retryable = path in ("/oauth2/token", "/n2/acctinfo") or bool(
        re.fullmatch(r"/(?:kr|gb)stock/(?:quote|inquiry)/v1/\w+", path))
    delays = iter(BACKOFF)
    refreshed = False
    while True:
        wait_for_slot()
        try:
            response = _post_once(url, token=token, **options)
            body = response[0] if include_headers else response
            if isinstance(body, dict):
                code = body.get("error_code") or body.get("rsp_cd")
                if code in ("IGW42903", "IGW40043"):
                    raise RuntimeError(f"API {code}")
            return response
        except RuntimeError as exc:
            message = str(exc)
            code = re.search(r"\bIGW\d+\b", message)
            error = code.group() if code else "unknown"
            status = re.match(r"API HTTP \d+", message)
            detail = f"{status.group() if status else 'API'} {error}"
            if retryable and error == "IGW42903":
                delay = next(delays, None)
                if delay is not None:
                    log_api_error(path, f"{detail} retry in {delay}s")
                    time.sleep(delay)
                    continue
            log_api_error(path, detail)
            if error == "IGW40043" and token:
                if token == Namuh._shared.get("token"):
                    Namuh._shared["expires"] = 0
                if retryable and not refreshed:
                    refreshed = True
                    token = Namuh("live").auth()
                    continue
            raise


def _post_once(url, *, data=None, token=None, form=False, headers=None, include_headers=False):
    request_headers = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}
    if token:
        request_headers["Authorization"] = f"Bearer {token}"
    body = urlencode(data or {}).encode() if form else json.dumps(data or {}).encode()
    try:
        if headers:
            request_headers.update(headers)
        with build_opener(NoRedirect()).open(Request(url, body, request_headers), timeout=15) as response:
            result = json.load(response)
            return (result, response.headers) if include_headers else result
    except HTTPError as exc:
        reason = ""
        try:   # 서버가 알려 주는 오류 코드·설명(예: 유효하지 않은 AppKey)을 함께 보여줍니다. 비밀 값은 포함되지 않습니다.
            body = json.load(exc)
            reason = f" {body.get('error_code') or body.get('rsp_cd') or ''} {body.get('error_description') or body.get('rsp_msg') or ''}".rstrip()
        except (ValueError, OSError, AttributeError):
            pass
        message = f"API HTTP {exc.code}{reason}"
        raise RuntimeError(message) from None
    except (URLError, OSError, ValueError) as exc:
        raise RuntimeError(f"API 연결 또는 응답 오류 ({type(exc).__name__})") from None


def load_env():
    """.env의 KEY=VALUE를 읽습니다. 이미 설정된 환경 변수는 덮어쓰지 않습니다."""
    path = ROOT / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip("'\"")
        if value and not os.environ.get(key.strip()):
            os.environ[key.strip()] = value


load_env()


def setting(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"환경 변수 {name}을 설정하세요.")
    return value


class Namuh:
    # 토큰은 연속 발급이 제한되므로 프로세스 안에서 모든 인스턴스가 공유합니다.
    _shared = {"token": "", "expires": 0}

    def __init__(self, mode):
        self.mode = mode
        self.base = MOCK if mode == "mock" else LIVE

    @property
    def token(self):
        return Namuh._shared["token"]

    @token.setter
    def token(self, value):
        Namuh._shared["token"] = value

    @property
    def expires(self):
        return Namuh._shared["expires"]

    @expires.setter
    def expires(self, value):
        Namuh._shared["expires"] = value

    def auth(self):
        # 만료 시각은 벽시계(time.time)로 잽니다. time.monotonic은 PC가 절전(Modern Standby)에 있던 시간을 세지 않아
        # 실제로는 만료된 토큰을 계속 쓰게 될 수 있습니다.
        if time.time() >= self.expires:
            key = setting("NHPLUG_APP_KEY")
            secret = setting("NHPLUG_APP_SECRET")
            query = urlencode(dict(appkey=key, appsecretkey=secret,
                                  grant_type="client_credentials", scope="oob"))
            result = post(f"{LIVE}/oauth2/token?{query}", form=True)
            self.token = result.get("access_token")
            if not self.token:
                raise RuntimeError("나무 접근 토큰을 발급받지 못했습니다.")
            self.expires = time.time() + max(0, int(result["expires_in"]) - 600)   # 만료 10분 전에 미리 갱신
        return self.token

    def call(self, path, fields):
        return post(self.base + path, token=self.auth(), data={"Input_0": fields})

    def price(self, symbol):
        result = self.call("/krstock/quote/v1/currentPrice", {"iem_cd": symbol, "market_cd": "KRX"})
        price = (result.get("Output_0") or {}).get("stck_prpr")
        if not re.fullmatch(r"[0-9]+", str(price)) or int(price) <= 0:
            raise RuntimeError(f"현재가 조회 실패 (응답 코드 {result.get('rsp_cd')})")
        return int(price)

    def fields(self, args):
        # 수동 주문: NHPLUG_ACCOUNT가 있으면 그것, 없으면 모의=ACCOUNT3, 실=ACCOUNT1(주계좌)
        account = (os.environ.get("NHPLUG_ACCOUNT", "").strip()
                   or setting("NHPLUG_ACCOUNT3" if self.mode == "mock" else "NHPLUG_ACCOUNT1"))
        result = post(LIVE + "/n2/acctinfo", token=self.auth(), data={"Input_0": {}})
        types = {"03"} if self.mode == "mock" else {"01", "02"}
        if not any(row.get("acct_no") == account and row.get("acct_type") in types
                   for row in result.get("Output_0") or []):
            raise RuntimeError("주문 환경에 맞는 나무 계좌를 확인하지 못했습니다.")
        return dict(act_no=account, iem_cd=args.symbol, orr_qty=args.quantity,
                    orr_pr=args.price, nmn_pr_tp_cd="01", orr_cnd_dit_cd="00",
                    ssl_nmn_pr_dit_cd="00", rmt_mkt_cd="KRX", sor_mkt_sli_yn="N")


TOKEN_FILE = ROOT / "kakao_token.json"


def kakao_token():
    """유효한 카카오 액세스 토큰. kakao_token.json(자동 갱신) 우선, 없으면 KAKAO_ACCESS_TOKEN."""
    rest = os.environ.get("KAKAO_REST_API_KEY", "").strip()
    if rest and TOKEN_FILE.is_file():
        data = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
        if data.get("access_token") and time.time() < data.get("expires_at", 0) - 300:
            return data["access_token"]
        if data.get("refresh_token"):
            form = dict(grant_type="refresh_token", client_id=rest, refresh_token=data["refresh_token"])
            secret = os.environ.get("KAKAO_CLIENT_SECRET", "").strip()
            if secret:
                form["client_secret"] = secret
            result = post("https://kauth.kakao.com/oauth/token", data=form, form=True)
            if not result.get("access_token"):
                raise RuntimeError("카카오 토큰 갱신 실패. python kakao_auth.py를 다시 실행하세요.")
            data["access_token"] = result["access_token"]
            data["expires_at"] = time.time() + int(result.get("expires_in", 21600))
            if result.get("refresh_token"):
                data["refresh_token"] = result["refresh_token"]
                data["refresh_expires_at"] = time.time() + int(result.get("refresh_token_expires_in", 5184000))
            TOKEN_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return data["access_token"]
    return os.environ.get("KAKAO_ACCESS_TOKEN", "").strip()


def kakao(message, token):
    template = {"object_type": "text", "text": message,
                "link": {"web_url": "https://www.nhplug.com"}}
    result = post("https://kapi.kakao.com/v2/api/talk/memo/default/send", token=token,
                  data={"template_object": json.dumps(template, ensure_ascii=False)}, form=True)
    if result.get("result_code") != 0:
        raise RuntimeError("카카오톡 메시지 발송 실패")


def notify(message, token):
    print(message, flush=True)
    if token:
        try:
            kakao(message, token)
        except RuntimeError as exc:
            print(f"카카오톡 알림 실패. 주문 상태는 주문 기록을 확인하세요. ({exc})", flush=True)


def submit(args, broker):
    label = "매수" if args.side == "buy" else "매도"
    message = f"[{args.mode}] {args.symbol} {label} {args.quantity}주 @ {args.price:,}원"
    if args.mode == "preview":
        print(message)
        return
    token = kakao_token() or setting("KAKAO_ACCESS_TOKEN")
    fields = broker.fields(args)
    path = "/krstock/order/v1/" + ("cashBuy" if args.side == "buy" else "cashSell")
    with sqlite3.connect(ROOT / "orders.sqlite3") as db:
        db.execute("""CREATE TABLE IF NOT EXISTS orders (
            mode TEXT, id TEXT, detail TEXT, result TEXT DEFAULT '확인 필요',
            PRIMARY KEY (mode, id))""")
        try:
            with db:
                db.execute("INSERT INTO orders (mode, id, detail) VALUES (?, ?, ?)",
                           (args.mode, args.id, message))
        except sqlite3.IntegrityError:
            raise RuntimeError("이미 사용한 주문 ID입니다. history에서 확인하세요.") from None
        try:
            result = broker.call(path, fields)
            number = (result.get("Output_0") or {}).get("mkt_orr_no")
            if not re.fullmatch(r"[0-9]+", str(number)) or int(number) == 0:
                raise RuntimeError(f"주문번호 없음 (응답 코드 {result.get('rsp_cd')})")
        except Exception as exc:
            notify(f"{message} | 접수 확인 필요 | ID {args.id}", token)
            raise RuntimeError(f"{exc}. 재주문 전에 나무 주문 내역을 확인하세요.") from None
        with db:
            db.execute("UPDATE orders SET result = ? WHERE mode = ? AND id = ?",
                       (f"주문 접수 {number}", args.mode, args.id))
    notify(f"{message} | 주문 접수 {number}", token)


def positive(value):
    if not re.fullmatch(r"[0-9]{1,12}", value) or int(value) < 1:
        raise argparse.ArgumentTypeError("양의 정수를 입력하세요.")
    return int(value)


def symbol(value):
    if not re.fullmatch(r"[0-9A-Z]{6}", value):
        raise argparse.ArgumentTypeError("6자리 국내 종목 코드를 입력하세요.")
    return value


def main():
    parser = argparse.ArgumentParser(description="나무 국내주식 지정가 주문과 카카오톡 알림")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("order", "watch"):
        cmd = commands.add_parser(name)
        cmd.add_argument("side", choices=("buy", "sell"))
        cmd.add_argument("symbol", type=symbol)
        cmd.add_argument("quantity", type=positive)
        cmd.add_argument("price", type=positive, help="지정가(원)")
        cmd.add_argument("--mode", choices=("preview", "mock", "live"), default="preview")
        cmd.add_argument("--id", help="실행할 주문마다 고유한 ID")
        cmd.add_argument("--confirm-live", action="store_true")
        if name == "watch":
            cmd.add_argument("--trigger", required=True, type=positive)
            cmd.add_argument("--when", required=True, choices=("at-or-below", "at-or-above"))
            cmd.add_argument("--minutes", required=True, type=positive)
    commands.add_parser("quote").add_argument("symbol", type=symbol)
    commands.add_parser("kakao-test")
    commands.add_parser("history")
    args = parser.parse_args()
    if args.command == "kakao-test":
        kakao("stockAuto 카카오톡 연결 테스트", kakao_token() or setting("KAKAO_ACCESS_TOKEN"))
        print("카카오톡 메시지를 보냈습니다.")
    elif args.command == "history":
        db_path = ROOT / "orders.sqlite3"
        if db_path.exists():
            with sqlite3.connect(db_path) as db:
                for row in db.execute("SELECT id, detail, result FROM orders ORDER BY rowid DESC"):
                    print(" | ".join(row))
        else:
            print("주문 기록이 없습니다.")
    elif args.command == "quote":
        print(Namuh("live").price(args.symbol))
    else:
        if args.mode != "preview" and not re.fullmatch(r"[A-Za-z0-9_-]{1,50}", args.id or ""):
            parser.error("모의·실계좌 주문에는 --id 영문/숫자/밑줄/하이픈 1~50자가 필요합니다.")
        if args.mode == "live" and not args.confirm_live:
            parser.error("실계좌 주문에는 --confirm-live가 필요합니다.")
        broker = Namuh(args.mode)
        if args.command == "watch":
            # Quotes come from the operating market regardless of order mode.
            quotes = Namuh("live")
            deadline = time.monotonic() + 60 * args.minutes
            while time.monotonic() < deadline:
                current = quotes.price(args.symbol)
                print(f"{args.symbol} 현재가 {current:,}원", flush=True)
                matched = current <= args.trigger if args.when == "at-or-below" else current >= args.trigger
                if matched and time.monotonic() < deadline:
                    if broker.base == LIVE:
                        broker.token, broker.expires = quotes.token, quotes.expires
                    break
                time.sleep(min(5, max(0, deadline - time.monotonic())))
            else:
                print("감시 시간이 만료되었습니다.")
                return
        submit(args, broker)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, sqlite3.Error, KeyboardInterrupt) as exc:
        raise SystemExit(str(exc) or "중단했습니다.") from None
