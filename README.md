# stockAuto

Python 3.10 이상에서 동작하는 국내주식 KRX 현금 지정가 주문 프로그램입니다. 직접 주문하거나 현재가가 지정한 조건에 도달했을 때 한 번 주문할 수 있습니다. 기존 전략을 확인할 수 없어 매매 방향, 종목, 수량, 지정가 및 발동 조건을 명령에서 지정합니다.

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

브라우저에서 [http://127.0.0.1:18765/stockauto/balance](http://127.0.0.1:18765/stockauto/balance)를 열어 계좌(주계좌·퀀트투자용)를 선택합니다. 예수금(D+1·D+2 포함), 총자산·순자산, 총매수·평가금액, 평가손익·수익률과 보유 종목별 수량·매입단가·현재가·평가손익을 확인할 수 있습니다. 미국주식은 같은 계좌번호로 함께 조회하며 원화로 환산한 금액(적용 환율, 환율 반영 수익률 포함)을 보여 줍니다. 통합 총자산은 국내 총자산(외화 예수금 포함)에 미국 주식 평가금액을 더한 값입니다. 이전 주소(`/stockauto/orders`)는 이 화면으로 이동합니다. 웹 화면은 이 PC에서 접속하는 조회 전용이며 카카오 토큰은 필요하지 않습니다. 서버를 종료하려면 실행 중인 PowerShell에서 Ctrl+C를 누르세요.

화면에서 계좌를 선택해 조회하며, 계정 설정 없이 예시 화면을 보려면 `python stock_web.py --mode demo`로 실행합니다.

Windows에서는 open_stock_web.cmd를 더블클릭해도 됩니다. 사용 가능한 포트를 자동으로 선택해 기본 브라우저에서 조회 화면을 엽니다.

## 계좌 구분 (.env)

| 변수 | 용도 | 자동매매 |
|---|---|---|
| `NHPLUG_ACCOUNT1` | 주계좌 | 적용 안 함(조회만) |
| `NHPLUG_ACCOUNT2` | 퀀트투자용 (실계좌) | 적용 |

웹 화면(`stock_web.py`)에서 계좌를 선택해 조회합니다(모의투자용은 표시하지 않음). 수동 주문(`stock_auto.py order`)은 `NHPLUG_ACCOUNT`가 있으면 그 계좌, 없으면 모의=`NHPLUG_ACCOUNT3`, 실=1번 계좌를 씁니다.

## RSI(14) 미국주식 자동 매수·매도 (`trader.py`)

**RSI(14) 신호는 `watchlist.json`의 `signal_symbol`(현재 `QQQ`) 일봉으로 계산하고, 실제 매매 종목은 `symbols`(현재 `QLD`)입니다.** **퀀트투자용 계좌(`NHPLUG_ACCOUNT2`)에만** 적용합니다. 모의투자용 계좌는 자동매매·웹 화면에서 제외했습니다(이전 국내주식 버전은 `trader_kr.py`에 보관, 스케줄 미등록).

- **매도: 개장 30분 후(10:00 ET)** — RSI(14) ≥ 70이면 매도가능수량 전량을 지정가(매수1호가)로 매도합니다.
- **매수: 마감 30분 전(15:30 ET)** — RSI(14) ≤ 30이면 달러 예수금 **전액**을 지정가(매도1호가)로 매수합니다(수량은 매수가능수량으로 제한, 감시 종목이 여럿이면 균등 분할). 매도도 전량이므로 **전량 매수·전량 매도**로 운용합니다.
- RSI는 신호 종목(QQQ)의 미국 일봉 종가 기준 Wilder 방식이며 마지막 봉은 실행 시점의 현재가입니다. 지정가와 수량은 매매 종목(QLD)의 호가·가격으로 정합니다. 기준값·비율은 `trader.py` 상단 상수에서 바꿉니다.
- 한국 시각으로는 동절기 매도 00:00 · 매수 05:30, 서머타임 매도 23:00 · 매수 04:30입니다. 작업 스케줄러에 4개(`stockAuto-US-Sell-Winter-0000`, `-Sell-Summer-2300`, `-Buy-Winter-0530`, `-Buy-Summer-0430`)를 등록했고, 코드가 미국 동부시간(서머타임 자동 계산)으로 해당 시각만 실행하며 나머지는 알림 없이 건너뜁니다. 2026-11-27부터 매일 동작하고 PC가 켜져 있거나 절전에서 깨울 수 있어야 합니다.
- 같은 날·계좌·종목·방향의 주문은 한 번만 냅니다(`orders.sqlite3`). 결과는 카카오톡과 `logs/`에 남깁니다.
- 미국 휴장일과 조기 폐장 등으로 장이 닫혀 있으면 주문하지 않고 "폐장" 알림만 보냅니다(조기 폐장 일정은 따로 확인하지 않음).

```powershell
python trader.py sell --dry-run --force-time   # 주문 없이 판단만 확인(장 시간 검사 생략)
python trader.py buy --dry-run --force-time
```

## 자동매매 이력

자동 주문을 낼 때마다 `trade_history.jsonl`에 한 줄(JSON)씩 기록합니다(시각, 계좌, 매수/매도, 종목, 수량, 주문가, RSI, 결과). dry-run과 중복으로 건너뛴 주문은 기록하지 않습니다. 웹 화면의 **자동매매 이력** 버튼(`/stockauto/history`)에서 계좌별로 최신순으로 볼 수 있습니다. 결과가 "접수 확인 필요"이면 나무 앱에서 주문을 확인하세요.
