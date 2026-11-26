"""카카오 토큰 발급 도우미 (최초 1회). 로그인·동의는 브라우저에서 직접 합니다.

  python kakao_auth.py

사전 준비 (카카오 디벨로퍼스 > 내 애플리케이션 > 해당 앱)
  1) .env에 KAKAO_REST_API_KEY=REST API 키  (앱 설정 > 앱 키)
  2) 카카오 로그인 활성화, Redirect URI에 아래 주소 등록: http://localhost:18766/callback
  3) 동의항목에서 '카카오톡 메시지 전송(talk_message)' 설정
  4) (보안 설정에서 Client Secret을 켰다면) .env에 KAKAO_CLIENT_SECRET도 추가

발급된 토큰은 kakao_token.json에 저장되며, 이후에는 리프레시 토큰으로 자동 갱신됩니다.
"""
import json
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from stock_auto import TOKEN_FILE, os, post, setting

PORT = 18766
REDIRECT = f"http://localhost:{PORT}/callback"


def token_request(form):
    """토큰 교환. 실패하면 카카오가 알려 주는 오류 코드·설명을 보여줍니다(비밀 값 제외)."""
    request = Request("https://kauth.kakao.com/oauth/token", urlencode(form).encode(),
                      {"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urlopen(request, timeout=15) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            body = json.load(exc)
        except ValueError:
            body = {}
        raise SystemExit(f"토큰 발급 실패 (HTTP {exc.code}): {body.get('error_code', '')} "
                         f"{body.get('error_description', body.get('error', ''))}") from None


def main():
    key = setting("KAKAO_REST_API_KEY")
    state = secrets.token_urlsafe(16)
    url = "https://kauth.kakao.com/oauth/authorize?" + urlencode(dict(
        client_id=key, redirect_uri=REDIRECT, response_type="code", scope="talk_message", state=state))
    received = {}

    class Callback(BaseHTTPRequestHandler):
        timeout = 10

        def do_GET(self):
            target = urlsplit(self.path)
            if target.path != "/callback":
                self.send_error(404)
                return
            received.update({k: v[0] for k, v in parse_qs(target.query).items()})
            body = "카카오 인증이 끝났습니다. 이 창을 닫고 터미널을 확인하세요.".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    print("브라우저에서 카카오 로그인과 동의를 진행하세요. 열리지 않으면 아래 주소를 직접 여세요.\n")
    print(url + "\n")
    with HTTPServer(("localhost", PORT), Callback) as server:
        server.timeout = 5
        webbrowser.open(url)
        deadline = time.monotonic() + 300
        while not received and time.monotonic() < deadline:
            server.handle_request()
    if not received:
        raise SystemExit("5분 안에 인증 응답이 없어 종료합니다. 다시 실행하세요.")
    if received.get("state") != state or "code" not in received:
        raise SystemExit(f"인증 실패: {received.get('error_description') or received.get('error') or '응답 확인 불가'}")

    form = dict(grant_type="authorization_code", client_id=key, redirect_uri=REDIRECT, code=received["code"])
    secret = os.environ.get("KAKAO_CLIENT_SECRET", "").strip()
    if secret:
        form["client_secret"] = secret
    result = token_request(form)
    if not result.get("access_token") or not result.get("refresh_token"):
        raise SystemExit("토큰을 받지 못했습니다. 동의항목(talk_message)과 Redirect URI를 확인하세요.")
    TOKEN_FILE.write_text(json.dumps(dict(
        access_token=result["access_token"], refresh_token=result["refresh_token"],
        expires_at=time.time() + int(result.get("expires_in", 21600)),
        refresh_expires_at=time.time() + int(result.get("refresh_token_expires_in", 5184000))),
        ensure_ascii=False), encoding="utf-8")
    print("토큰을 kakao_token.json에 저장했습니다. 이제 아래 명령으로 연결을 확인하세요.\n  python stock_auto.py kakao-test")


if __name__ == "__main__":
    main()
