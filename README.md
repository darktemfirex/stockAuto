# stockAuto

Python 3.10 이상에서 동작하는 국내주식 KRX 현금 지정가 주문 프로그램입니다. 직접 주문하거나 현재가가 지정한 조건에 도달했을 때 한 번 주문할 수 있습니다. 기존 전략을 확인할 수 없어 매매 방향, 종목, 수량, 지정가 및 발동 조건을 명령에서 지정합니다.

## 프로그램 구조도

### 실행 구조

[모바일 앱](https://darktemfirex.github.io/stockAuto/)은 GitHub Pages에서 설치합니다. 잔고와 매매일지는 Tailscale을 통해 집 PC에 직접 요청합니다. 휴대폰 앱을 닫아도 집 PC의 예약 작업은 독립적으로 실행됩니다.

```mermaid
flowchart TD
    Pages["GitHub Pages"] -->|앱 설치 및 화면 업데이트| Phone["모바일 앱"]
    Phone <-->|Tailscale HTTPS · 포트 10000| Auth

    subgraph Home["집 PC"]
        Auth["Tailscale 계정 확인 · webauth.py"] <--> Web["웹서버와 모바일 API<br/>stock_web.py · mobile_api.py"]
        Scheduler["Windows 작업 스케줄러"] -->|시장별 예약 실행| Jobs["자동매매 · QQQ RSI 판단<br/>미국 trader.py · 국내 trader_kr.py"]
        Web <-->|의견 작성 및 조회| Notes[("journal_notes.sqlite3")]
        Jobs -->|주문 결과 기록| Journal[("trade_history.jsonl")]
        Journal -->|매매일지 조회| Web
        Jobs <-->|단계 및 대기 상태 갱신| State[("매수 단계 · 매도 신호")]
        State -->|신호 상태 조회| Web
        Web <-->|잔고 및 시세 조회| Broker["공통 증권 API · stock_auto.py<br/>인증 및 호출 간격 관리"]
        Jobs <-->|시세 조회 및 주문| Broker
    end

    Broker <-->|조회 및 주문 접수| NH["나무증권 API"]
    Jobs -->|매매 신호 · 주문 결과 · 오류| Kakao["카카오톡 알림"]
```

### 배포 경로

```mermaid
flowchart TD
    Dev["개발 PC · 수정 및 테스트"] -->|git push| Main["GitHub · stockAuto main"]
    Main -->|docs 폴더 자동 게시| Pages["GitHub Pages"]
    Pages -->|앱 다시 열기| Phone["휴대폰 · 최신 화면"]
    Main -->|집 PC에서 수동 업데이트| Pull["git pull --ff-only origin main"]
    Pull -->|웹서버 재시작| Server["집 PC · 최신 웹 API"]
    Pull -->|다음 예약 실행| Trading["집 PC · 최신 매매 전략과 종목 비중"]
    Phone <-->|Tailscale| Server
```

화면만 변경했다면 Pages 게시가 끝난 뒤 앱을 다시 엽니다. 서버 API나 매매 설정을 변경했다면 집 PC에서도 최신 소스를 받아야 합니다. [모바일 앱 설치와 연결 방법](#github-pages-모바일-앱)을 참고하세요.

## 실행 예시

PowerShell에서 이 폴더를 열고 실행합니다.

```powershell
python stock_auto.py --help
python stock_auto.py order buy 005930 1 70000
python stock_auto.py order sell 005930 1 71000
python stock_auto.py quote 005930
python stock_auto.py watch buy 005930 1 70000 --trigger 70000 --when at-or-below --minutes 10
python stock_auto.py history
```

기본 `preview` 모드는 주문 내용을 표시합니다. `watch`는 현재가 조회에 나무 앱 키가 필요하며, 터미널에서 실행 중인 동안 5초 간격으로 확인합니다. 주문이 접수되더라도 지정가 체결 여부는 나무 앱에서 확인합니다.

## 연동 설정

현재 PowerShell 세션에 다음 환경 변수를 설정합니다. 예시 값을 본인 값으로 교체하세요.

```powershell
$env:NHPLUG_APP_KEY = '나무 앱 키'
$env:NHPLUG_APP_SECRET = '나무 앱 시크릿'
$env:NHPLUG_ACCOUNT = '나무 API 계좌번호'
$env:KAKAO_ACCESS_TOKEN = 'talk_message에 동의한 카카오 사용자 액세스 토큰'
python stock_auto.py kakao-test
```

카카오 디벨로퍼스에서 카카오 로그인, 리다이렉트 URI, 제품 링크, `talk_message` 동의를 설정합니다. 이 프로그램은 제공된 액세스 토큰을 사용하므로 만료 후 갱신한 토큰으로 교체하세요. 알림은 카카오톡 나와의 채팅으로 전송됩니다.

나무 모의투자 계좌(유형 03)를 설정한 뒤 다음처럼 실행합니다.

```powershell
python stock_auto.py order buy 005930 1 70000 --mode mock --id example-buy-001
```

실계좌에서는 해당 계좌를 설정하고 `--mode live --confirm-live --id 고유ID`를 함께 지정합니다. 지정가 주문 접수 또는 접수 확인 필요 상태를 카카오톡으로 알립니다. 같은 모드의 같은 주문 ID는 중복 전송을 막습니다. 접수 확인 필요 상태가 기록되면 새 ID로 다시 주문하기 전에 나무 앱에서 기존 주문을 확인하세요.

[나무 PLUG API](https://www.nhplug.com/llms-full.txt) · [카카오톡 메시지 API](https://developers.kakao.com/docs/ko/kakaotalk-message/rest-api)

## 계좌 잔액·현황 웹 화면

위의 나무 환경 변수 `NHPLUG_APP_KEY`, `NHPLUG_APP_SECRET`, `NHPLUG_ACCOUNT`를 설정한 PowerShell에서 실행합니다.

```powershell
python stock_web.py
```

브라우저에서 [http://127.0.0.1:18765/stockauto/balance](http://127.0.0.1:18765/stockauto/balance)를 열어 계좌(주계좌·퀀트투자용)를 선택합니다. 맨 위에 **총자산·평가손익(수익률)·전일 대비**를 크게 보여 주고, 아래에 국내·미국 보유 종목을 **한 줄씩**(종목·수량·평가금액·평가손익·수익률·전일 대비) 나열합니다. 예수금(D+1·D+2 포함)·순자산·적용 환율 같은 자세한 수치는 **"자세히 보기"** 를 눌러야 펼쳐집니다. 미국주식은 같은 계좌번호로 함께 조회하며 원화로 환산한 금액을 보여 주고, 통합 총자산은 국내 총자산(외화 예수금 포함)에 미국 주식 평가금액을 더한 값입니다. 이전 주소(`/stockauto/orders`)는 이 화면으로 이동합니다. 웹 화면은 이 PC에서 접속하는 조회 전용이며 카카오 토큰은 필요하지 않습니다. 서버를 종료하려면 실행 중인 PowerShell에서 Ctrl+C를 누르세요.

화면에서 계좌를 선택해 조회하며, 계정 설정 없이 예시 화면을 보려면 `python stock_web.py --mode demo`로 실행합니다.

Windows에서는 open_stock_web.cmd를 더블클릭해도 됩니다. 사용 가능한 포트를 자동으로 선택해 기본 브라우저에서 조회 화면을 엽니다.

## 계좌 구분 (.env)

| 변수 | 용도 | 자동매매 |
|---|---|---|
| `NHPLUG_ACCOUNT1` | 주계좌 | 적용 (매도: QQQ RSI 80 돌파 후 첫 70 이하) |
| `NHPLUG_ACCOUNT2` | 퀀트투자용 (실계좌) | 적용 (매도: QQQ RSI 80 돌파 후 첫 70 이하) |

웹 화면(`stock_web.py`)에서 계좌를 선택해 조회합니다(모의투자용은 표시하지 않음). 수동 주문(`stock_auto.py order`)은 `NHPLUG_ACCOUNT`가 있으면 그 계좌, 없으면 모의=`NHPLUG_ACCOUNT3`, 실=1번 계좌를 씁니다.

## RSI(14) 미국주식 자동 매수·매도 (`trader.py`)

**RSI(14) 신호는 `watchlist.json`의 `signal_symbol`(현재 `QQQ`) 일봉으로 계산하고, 실제 매수 종목은 `symbols`(현재 `QLD` 70%, `TQQQ` 30%)입니다.** **매수는 단계매수**입니다: QQQ RSI가 **전일 마감 RSI보다 30 → 20 → 15 아래로 처음 내려올 때마다** 각각 **첫 매수 때 예수금의 30% · 30% · 40%**를 매수합니다(진행 상태는 `buy_state.json`, 기준은 `accounts.py`의 `BUY_STAGES`). 하루에 여러 기준을 한꺼번에 내려가면 해당 단계 비율을 합산하고, 전량 매도 뒤에는 기록이 지워져 처음부터 다시 시작합니다. **주계좌(`NHPLUG_ACCOUNT1`)와 퀀트투자용 계좌(`NHPLUG_ACCOUNT2`)에만** 적용합니다(계좌별 규칙은 `accounts.py`의 `RULES`). 모의투자용 계좌는 자동매매·웹 화면에서 제외했습니다.

## RSI(14) 국내주식 자동 매수 (`trader_kr.py`)

- **대상**: 매수는 주계좌(`NHPLUG_ACCOUNT1`)만, 매도는 두 계좌의 국내 보유 종목 전체입니다(아래 매도 규칙 참고).
- **종목·비중**: `watchlist_kr.json`의 ACE 코스피(305050), KODEX 레버리지(122630), KODEX 반도체레버리지(494310)를 **4 : 4 : 2 = 40·40·20%**로 매수합니다.
- **규칙(미국과 동일한 단계매수)**: QQQ RSI(14)가 **전일 마감 RSI보다 30 → 20 → 15 아래로 처음 내려올 때마다** 각각 **첫 매수 때 원화 예수금의 30% · 30% · 40%**를 위 비중(4:4:2)대로 나눠 한국 현재가 지정가로 매수합니다(종목 자체 RSI는 보지 않음). 15:20 KST에는 미국장이 닫혀 있어 직전 미국장 마감 종가까지로 계산합니다. 진행 상태는 `buy_state_kr.json`에 있고, 전량 매도 뒤에는 기록이 지워져 처음부터 다시 시작합니다. 예수금이 0원이면 신호가 나도 사지 못합니다.
- **시각**: 평일 **15:20(KST)**, 작업 스케줄러 `stockAuto-KR-Buy-1520`. 휴장일은 "오늘 일봉이 없습니다" 알림만 갑니다. 같은 날·계좌·종목은 한 번만 주문하고 결과는 카카오톡으로 보냅니다.

```powershell
python trader_kr.py buy --dry-run --force-time   # 주문 없이 판단만 확인
```

- **매도(두 계좌 공통, QQQ 기준)**: QQQ 일봉 RSI(14)가 **80 이상이 되면 '고점 도달'을 기록**하고, 그 뒤 RSI가 **처음 70 이하로 내려오면 두 계좌의 보유 종목 전체를 전량 매도**합니다.
  - **미국 보유분**: 개장 30분 후(10:00 ET) 판단해 같은 시각에 매수1호가 지정가로 매도합니다.
  - **국내 보유분**: 같은 신호로 `sell_state.json`에 국내 매도 대기가 표시되고, 다음 한국장(평일 09:30 `stockAuto-KR-Sell-0930`)에서 현재가 지정가로 전량 매도합니다(`trader_kr.py sell`). 대기가 없으면 아무것도 하지 않습니다.
  - RSI는 직전 마감까지의 일봉 종가로 계산해 장중에 값이 흔들리지 않습니다. 판단은 하루 한 번이라 70 아래로 크게 떨어진 값에서 팔 수도 있습니다.
  - 고점 기록은 `python trader.py arm`(수동 기록) / `disarm`(해제) / `status`(확인)로 다룹니다. 매도 후에는 기록이 지워져, 다시 80을 넘어야 다음 매도가 가능합니다. 일부 주문이 실패하면 기록을 유지해 다음 실행에서 다시 시도합니다.
  - **자동 매도 전체를 끄려면** `trader.py`의 `SELL_ENABLED = False`로 바꾸세요(미국 매도). 국내 매도는 `stockAuto-KR-Sell-0930` 작업을 해제합니다.
- **매수: 마감 30분 전(15:30 ET)** — RSI(14) ≤ 30이면 달러 예수금 **전액**을 지정가(매도1호가)로 매수합니다(수량은 매수가능수량으로 제한, 종목이 여럿이면 `weights` 비중대로 분할). 매도도 전량이므로 **전량 매수·전량 매도**로 운용합니다.
- RSI는 신호 종목(QQQ)의 미국 일봉 종가 기준 Wilder 방식이며 마지막 봉은 실행 시점의 현재가입니다. 지정가와 수량은 각 매수 종목의 호가·가격으로 정하며, 정수 주만 사기 때문에 종목별 비중 예산에서 남는 금액은 쓰지 않습니다. 기준값·비율은 `trader.py` 상단 상수에서 바꿉니다.
- 한국 시각으로는 동절기 매도 00:00 · 매수 05:30, 서머타임 매도 23:00 · 매수 04:30입니다. 작업 스케줄러에 4개(`stockAuto-US-Sell-Winter-0000`, `-Sell-Summer-2300`, `-Buy-Winter-0530`, `-Buy-Summer-0430`)와 국내용 2개(`stockAuto-KR-Buy-1520`, `stockAuto-KR-Sell-0930`)를 등록했고, 코드가 미국 동부시간(서머타임 자동 계산)으로 해당 시각만 실행하며 나머지는 알림 없이 건너뜁니다. 2026-11-27부터 매일 동작하고 PC가 켜져 있거나 절전에서 깨울 수 있어야 합니다.
- **카카오톡 알림은 3~5줄 요약**(`kmsg.py`)입니다. 상세 리포트는 콘솔과 `logs/`에만 남고, `--dry-run`에서는 "카카오톡 요약 미리보기"로 형식을 확인할 수 있습니다. 국내 작업은 `run_kr_buy.cmd`(15:20), `run_kr_sell.cmd`(09:30)가 실행합니다.
- 같은 날·계좌·종목·방향의 주문은 한 번만 냅니다(`orders.sqlite3`). 결과는 카카오톡과 `logs/`에 남깁니다.
- 미국 휴장일과 조기 폐장 등으로 장이 닫혀 있으면 주문하지 않고 "폐장" 알림만 보냅니다(조기 폐장 일정은 따로 확인하지 않음).

```powershell
python trader.py sell --dry-run --force-time   # 주문 없이 판단만 확인(장 시간 검사 생략)
python trader.py buy --dry-run --force-time
```

## 주식 매매일지

자동 주문을 낼 때마다 `trade_history.jsonl`에 한 줄(JSON)씩 기록합니다(시각, 계좌, 매수/매도, 종목, 수량, 주문가, RSI, 결과). dry-run과 중복으로 건너뛴 주문은 기록하지 않습니다. 웹 화면의 **주식 매매일지** 버튼(`/stockauto/journal`)에서 계좌별로 최신순으로 볼 수 있습니다. 결과가 "접수 확인 필요"이면 나무 앱에서 주문을 확인하세요.

각 주문에서 **내 의견 작성**을 눌러 최대 2,000자까지 저장할 수 있습니다. 수정할 때 내용을 비워 저장하면 의견만 삭제됩니다. 의견은 웹서버의 `journal_notes.sqlite3`에 저장되며 같은 서버에 접속하는 사용자에게 공유됩니다. 백업 시 주문 이력과 의견 파일을 함께 보관하세요.

## 자동매매 원칙 화면

웹 화면의 **매매 원칙** 버튼(`/stockauto/rules`)에서 신호 종목, 매수·매도 조건, 실행 시각(한국/미국), 안전장치를 흐름도로 볼 수 있습니다. 값은 `trader.py`와 `watchlist.json`에서 읽어서 규칙을 바꾸면 화면도 함께 바뀝니다. 화면을 열 때마다 신호 종목의 **현재 RSI와 신호 상태(매수·매도·대기), 시장 상태**를 조회해 RSI 막대에 현재 위치를 표시합니다(장이 닫혀 있으면 마지막 시세 기준 참고값).

## 다크 모드

웹 화면은 **다크 모드가 기본**입니다. 화면 오른쪽 위의 **라이트 모드/다크 모드** 버튼으로 바꿀 수 있고, 선택은 브라우저 쿠키(`stockauto_theme`)에 1년간 저장됩니다. 서버가 화면을 만들 때 테마를 정해서 깜빡임이 없고, 스크립트를 쓰지 않습니다.

## 모바일 접속 (PWA)

서버는 이 PC에서 계속 실행하고(`127.0.0.1`에만 열림), 휴대폰은 Tailscale의 **개인 전용 HTTPS 주소**로 접속합니다. 인터넷에 공개하지 않습니다(Funnel 사용 금지). 접근은 **허용한 구글 계정 이메일**로 제한합니다.

1. `.env`에 허용할 구글 계정(= Tailscale에 로그인한 계정)과 접속 주소를 적습니다. 여러 개면 쉼표로 구분합니다.
   ```
   STOCKAUTO_ALLOWED_EMAILS=내구글계정@gmail.com
   STOCKAUTO_ALLOWED_HOSTS=내PC이름.내tailnet.ts.net
   ```
2. PC에서 Tailscale 개인 HTTPS를 연결합니다(포트 10000, Funnel 아님).
   ```powershell
   & "C:\Program Files\Tailscale\tailscale.exe" serve --bg --https=10000 http://127.0.0.1:18765
   ```
3. 휴대폰에서 Tailscale 앱을 켜고(같은 구글 계정으로 로그인) 크롬(안드로이드) 또는 사파리(아이폰)로 `https://내PC이름.내tailnet.ts.net:10000/stockauto/balance`를 엽니다. 비밀번호 없이 열리며, **홈 화면에 추가/앱 설치**를 하면 앱처럼 실행됩니다. 크롬(안드로이드)에서 설치 가능 상태가 되면 화면 아래에 **"앱 설치" 안내 막대**가 자동으로 나타나고(`pwa/pwa.js`), 누르면 설치 확인 창이 뜹니다. "나중에"를 누르면 7일간 숨기며, 이미 앱으로 실행 중이면 나타나지 않습니다. 아이폰 사파리는 설치 이벤트가 없어 "공유 → 홈 화면에 추가" 안내 문구만 보여 줍니다.
4. 연결을 끊으려면 `tailscale serve --https=10000 off`를 실행합니다.

**접근 제한 방식**: 서버는 접속한 기기의 Tailscale 로그인 계정을 `tailscale whois`로 직접 확인해, 허용 목록에 있는 이메일만 통과시킵니다. 허용 목록에 없는 계정, 태그 기기(Funnel 중계 등), 확인할 수 없는 접속은 403입니다. 요청 헤더에 적힌 이메일은 믿지 않고(위조 방지), 프록시가 붙인 접속 IP를 조회합니다. 이 PC에서 `127.0.0.1`로 직접 여는 것은 그대로 허용합니다.

`STOCKAUTO_ALLOWED_EMAILS`가 비어 있고 `STOCKAUTO_WEB_PASSWORD`가 있으면 비밀번호 로그인 방식으로 동작합니다(이메일 방식이 켜져 있으면 비밀번호는 쓰지 않으므로 지워도 됩니다). 둘 다 없으면 이 PC에서만 열립니다. 서비스 워커는 계좌 화면을 캐시하지 않고 연결 실패 안내 화면만 저장합니다.

## 전일 대비 증감

잔액·현황 화면에 전일 대비 증감을 함께 보여줍니다(상승은 빨강, 하락은 파랑).

- **종목별**: 보유 종목 표의 **전일 대비** 칸에 평가금액 증감(원)과 등락률을 보여줍니다. 국내는 시세 API의 전일 종가, 미국은 직전 거래일 종가와 비교한 주가 변동분이며 원화로 환산합니다(환율 변동은 제외, 단가 아래 작은 글씨는 달러 기준 등락).
- **당일 매수분은 0**: 오늘 산 수량은 어제 보유하지 않았으므로 전일 대비 금액·등락률 계산(기준금액 포함)에서 제외하고 "당일매수"로 표시합니다. 전량 오늘 샀으면 0원·0.00%입니다. 미국은 응답의 당일 매수 체결 수량(`byn_cns_qty`)을 쓰고, 국내는 `holdings_history.jsonl`에 날짜별 보유 수량을 기록해 전일 기록보다 늘어난 만큼을 오늘 매수분으로 봅니다(기록이 없는 첫날과 며칠 열지 않은 사이의 매수는 구분하지 못합니다).
- **보유 종목 합계**: 통합·국내·미국 구역에 "보유 종목 전일 대비" 카드가 있습니다.
- **총자산 전일 대비**: 전날 총자산을 알려 주는 API가 없어서 `asset_history.jsonl`에 총자산을 기록해 비교합니다. 화면을 열 때, 자동매매(`trader.py`)가 실행될 때, `python snapshots.py`를 실행할 때 기록하며, 기록이 쌓이기 시작한 다음 날부터 "총자산 전일 대비(기록 날짜)"가 표시됩니다. 입출금도 포함된 값입니다.

## Tailscale 앱 없이 접속 (인터넷 공개 + 비밀번호 로그인)

폰에 Tailscale 앱을 깔지 않고 접속하려면 `:10000` 주소를 인터넷에 공개(Funnel)하고 **비밀번호 로그인**을 씁니다. 실계좌 정보가 보이는 화면이므로 비밀번호가 설정되기 전에는 공개하지 마세요.

1. `powershell -ExecutionPolicy Bypass -File .\set_web_password.ps1` — 비밀번호(4자 이상, 4자리 숫자 가능)를 `.env`의 `STOCKAUTO_WEB_PASSWORD`에 저장합니다. 4자 미만이면 비밀번호 기능이 꺼진 것으로 취급합니다. 12자 미만은 추측당하기 쉬워서 5회 실패마다 1시간부터(반복 시 2배, 최대 24시간) 로그인이 잠깁니다.
2. 웹 서버 재시작: `Stop-ScheduledTask -TaskName stockAuto-Web; Start-ScheduledTask -TaskName stockAuto-Web`
3. 공개: `tailscale funnel --bg --https=10000 http://127.0.0.1:18765` (되돌리기: `tailscale funnel --https=10000 off` 후 `tailscale serve --bg --https=10000 http://127.0.0.1:18765`)
4. 어느 기기에서나 `https://내PC이름.내tailnet.ts.net:10000/stockauto/balance`를 열고 비밀번호로 로그인합니다.

혼합 모드로 동작합니다: Tailscale로 들어온 허용 이메일은 비밀번호 없이, 그 외 접속은 비밀번호 로그인을 거칩니다. 로그인은 연속 5회 실패하면 잠기고(12자 이상 5분부터 최대 1시간, 12자 미만 1시간부터 최대 24시간), 세션 쿠키는 HttpOnly·Secure·SameSite=Lax이며 1년 유지됩니다(Strict로 두면 다른 사이트의 링크로 들어올 때 쿠키가 빠져 매번 로그인을 묻습니다)(홈 화면에 설치한 앱과 브라우저는 쿠키가 따로라 각각 한 번씩 로그인합니다). `STOCKAUTO_ALLOWED_HOSTS`에 없는 Host는 403입니다.

## 웹 서버 자동 실행

작업 스케줄러의 `stockAuto-WebServer` 작업이 **Windows에 로그인할 때(20초 뒤)** 웹 서버를 백그라운드로 실행합니다(실패하면 1분 간격으로 최대 3번 재시도). 서버가 이미 떠 있으면 두 번째 서버는 바로 종료되어 중복되지 않습니다. 로그인하기 전에는 실행되지 않으므로, PC를 재부팅했다면 로그인해야 휴대폰에서 접속됩니다.

```powershell
Start-ScheduledTask -TaskName stockAuto-WebServer      # 지금 시작
Stop-ScheduledTask -TaskName stockAuto-WebServer       # 중지
Unregister-ScheduledTask -TaskName stockAuto-WebServer -Confirm:$false   # 자동 실행 해제
```


## GitHub Pages 모바일 앱

[설치 화면](https://darktemfirex.github.io/stockAuto/)은 main 브랜치의 docs 폴더만 배포합니다. 기존 PC 웹 화면과 다른 앱이므로 새 주소에서 홈 화면에 추가하세요. 앱 설치 자체는 집 PC가 꺼져 있어도 가능합니다.

1. 집 PC의 stockAuto 폴더에서 `git pull --ff-only origin main` 실행 후 기존 웹서버만 재시작합니다. 매매 스케줄은 변경하지 않습니다.
2. Tailscale Serve의 HTTPS 10000 포트와 기존 `STOCKAUTO_ALLOWED_HOSTS`, `STOCKAUTO_ALLOWED_EMAILS` 설정을 사용합니다. 모바일 API는 허용된 Tailscale 신원만 받습니다. 로컬 직접 접속이나 비밀번호 쿠키만으로는 접근할 수 없습니다.
3. 휴대폰에서 Tailscale을 켜고 설치한 앱의 연결 설정에 기존 Tailscale 잔고 주소를 입력합니다. 브라우저에서 로컬 네트워크 접근을 요청하면 이 앱에 허용하세요. 기기에 서버 주소가 저장되며 연결 설정에서 삭제할 수 있습니다.
4. 정적 화면만 변경하면 Pages 게시 후 앱을 다시 열면 됩니다. Python API, 자동매매 조건, 종목 등 서버 변경은 집 PC에서 별도로 업데이트해야 합니다.

Pages는 설치 파일만 제공합니다. 앱은 중개 서버 없이 브라우저에서 집 PC로 직접 연결하고, 잔고·일지 응답을 서비스 워커에 캐시하지 않습니다. 주문 실행 API는 없습니다. GitHub Pages의 동일 출처는 저장소 경로를 구분하지 않으므로 같은 계정의 다른 Pages 사이트와 배포 권한도 신뢰할 수 있게 관리하세요. docs 폴더에 개인 설정, 이력, 인증 정보를 넣지 마세요.
