"""웹 화면 접근 제어.

1) 이메일 모드(권장): .env의 STOCKAUTO_ALLOWED_EMAILS에 허용할 계정 이메일을 적으면, Tailscale을 통해 들어온
   요청의 로그인 계정(구글 계정)을 `tailscale whois`로 확인해 허용된 이메일만 통과시킵니다. 비밀번호는 쓰지 않습니다.
   이 PC에서 직접(127.0.0.1) 여는 것은 그대로 허용합니다.
2) 비밀번호 모드: 이메일 모드가 꺼져 있고 STOCKAUTO_WEB_PASSWORD가 있으면 비밀번호 로그인을 요구합니다.
둘 다 없으면 이 PC에서만 열리는 기본 상태입니다.
"""
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SECRET_FILE = ROOT / ".web_secret"
COOKIE = "stockauto_session"
SESSION_SECONDS = 30 * 24 * 3600
MAX_FAILURES = 5
LOCK_SECONDS = 300

_failures = {"count": 0, "until": 0.0}


def password():
    return os.environ.get("STOCKAUTO_WEB_PASSWORD", "").strip()


def enabled():
    return bool(password())


def _key():
    if not SECRET_FILE.is_file():
        SECRET_FILE.write_text(secrets.token_hex(32), encoding="ascii")
    secret = bytes.fromhex(SECRET_FILE.read_text(encoding="ascii").strip())
    return hmac.new(secret, password().encode("utf-8"), hashlib.sha256).digest()


def _sign(expires):
    return hmac.new(_key(), str(expires).encode("ascii"), hashlib.sha256).hexdigest()


def issue_token():
    expires = int(time.time()) + SESSION_SECONDS
    return f"{expires}.{_sign(expires)}"


def valid_token(token):
    try:
        expires, signature = token.split(".", 1)
        if int(expires) < time.time():
            return False
        return hmac.compare_digest(signature, _sign(int(expires)))
    except (ValueError, AttributeError):
        return False


def lock_remaining():
    return max(0, int(_failures["until"] - time.time()))


def check_password(attempt):
    """맞으면 True. 연속 실패가 쌓이면 잠시 모든 로그인 시도를 막습니다."""
    if lock_remaining():
        return False
    given = hashlib.sha256(attempt.encode("utf-8")).digest()
    expected = hashlib.sha256(password().encode("utf-8")).digest()
    if hmac.compare_digest(given, expected):
        _failures["count"] = 0
        return True
    time.sleep(0.6)
    _failures["count"] += 1
    if _failures["count"] >= MAX_FAILURES:
        _failures.update(count=0, until=time.time() + LOCK_SECONDS)
    return False


# ---------- 이메일(Tailscale 신원) 모드 ----------
LOOPBACK = ("127.0.0.1", "::1")
PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded", "Tailscale-User-Login")
_whois_cache = {}


def allowed_emails():
    return {e.strip().lower() for e in os.environ.get("STOCKAUTO_ALLOWED_EMAILS", "").split(",") if e.strip()}


def identity_enabled():
    return bool(allowed_emails())


def password_mode():
    return enabled() and not identity_enabled()


def _tailscale_cli():
    configured = os.environ.get("STOCKAUTO_TAILSCALE_CLI", "").strip()
    default = r"C:\Program Files\Tailscale\tailscale.exe"
    return configured or (default if os.path.isfile(default) else shutil.which("tailscale"))


def whois_login(ip):
    """Tailscale이 확인한 해당 IP 기기의 로그인 계정(소문자). 알 수 없으면 None. 60초 캐시."""
    cached = _whois_cache.get(ip)
    if cached and cached[1] > time.time():
        return cached[0]
    cli = _tailscale_cli()
    login = None
    if cli:
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.run([cli, "whois", "--json", ip], capture_output=True, timeout=5,
                                 creationflags=flags)
            if out.returncode == 0:
                profile = (json.loads(out.stdout.decode("utf-8", "replace")).get("UserProfile") or {})
                login = (profile.get("LoginName") or "").strip().lower() or None
        except (OSError, ValueError, subprocess.SubprocessError):
            login = None
    _whois_cache[ip] = (login, time.time() + 60)
    return login


def check_identity(headers, peer):
    """(허용된 사용자, 거부된 계정). 허용: "local"(이 PC) 또는 이메일, 거부이면 (None, 확인된 계정 또는 None)."""
    if peer not in LOOPBACK:
        return None, None
    if not any(h in headers for h in PROXY_HEADERS):
        return "local", None          # 프록시를 거치지 않은 이 PC의 직접 접속
    # 프록시가 붙인 접속 기기 IP(가장 오른쪽 값)로 Tailscale에 조회합니다. 클라이언트가 보낸 값은 믿지 않습니다.
    forwarded = [part.strip() for part in headers.get("X-Forwarded-For", "").split(",") if part.strip()]
    try:
        ip = str(ipaddress.ip_address(forwarded[-1])) if forwarded else None
    except ValueError:
        ip = None
    login = whois_login(ip) if ip else None
    claimed = (headers.get("Tailscale-User-Login") or "").strip().lower()
    if claimed and login and claimed != login:
        return None, login            # 헤더와 조회 결과가 다르면 거부
    if login and login in allowed_emails():
        return login, None
    return None, login
