"""카카오톡 알림용 짧은 요약 메시지 만들기 (미국·국내 자동매매 공통).

상세 리포트는 콘솔과 logs/ 파일에만 남기고, 카카오톡에는 아래 형식의 요약만 보냅니다.

  [미국 매수] 12/03 05:30
  QQQ RSI 41.2 (매수 ≤30)
  → 매수 신호 없음

  [미국 매수] 12/03 05:30
  QQQ RSI 28.4 (매수 ≤30)
  주계좌 QLD 10주 $85.20 접수
  퀀트투자용 TQQQ 5주 $60.10 접수
"""


def short_status(status):
    """place()가 돌려준 결과 문장을 한 단어로 줄입니다."""
    if status.startswith("주문 접수"):
        return "접수"
    if "dry-run" in status:
        return "예정"
    if status.startswith("오늘 이미 처리됨"):
        return "오늘 이미 처리됨"
    return "접수확인 필요! 나무 앱 확인"


def short_err(exc):
    """오류 메시지를 한 줄로 줄입니다."""
    text = str(exc)
    if "AppKey" in text:
        return "오류: API 키 무효(IGW40031) - 앱키 확인 필요"
    if "IGW40043" in text:
        return "오류: API 토큰 재발급 실패"
    text = " ".join(text.split())
    return "오류: " + (text if len(text) <= 60 else text[:57] + "...")


class Brief:
    """한 번의 실행에서 모인 요약 줄들. add(None, 글)은 공통 줄, add(라벨, 글)은 계좌별 줄입니다."""

    def __init__(self):
        self.common = []
        self.rows = []   # (계좌 라벨, 글)

    def add(self, label, text):
        if label is None:
            self.common.append(text)
        else:
            self.rows.append((label, text))

    def build(self, head):
        lines = [head, *self.common]
        rows = self.rows
        labels = []
        for label, _ in rows:
            if label not in labels:
                labels.append(label)
        texts = {text for _, text in rows}
        if len(labels) > 1 and len(texts) == 1:
            # 모든 계좌가 같은 결과(예: 같은 오류, 같은 '신호 없음')이면 한 줄로 합칩니다.
            lines.append(f"→ {rows[0][1]}")
        else:
            lines += [f"{label} {text}" for label, text in rows]
        return "\n".join(lines)
