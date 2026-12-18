"""국내·미국 자동매매 카카오톡 요약."""


def heading(market, action, now, dry):
    side = "매도" if action == "sell" else "매수"
    return f"[{market} {side}] {now:%m/%d %H:%M} KST" + (" (모의 실행)" if dry else "")


def buy_wait(left):
    return "매수 신호 없음 · 대기 RSI " + "·".join(left) if left else "매수 단계 모두 완료"


def order_line(name, qty, price, status, stages=None, pct=None):
    line = f"{name} {qty}주 × {price} · {short_status(status)}"
    return line if stages is None else f"{line} (RSI {stages} · {pct:.0%})"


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

    def buy_signal(self, signal, prev, value):
        line = f"{signal} RSI(14) | 전일 {prev:.1f} → 최근 {value:.1f}"
        if line not in self.common:
            self.add(None, line)

    def sell_signal(self, signal, value, day, arm, trigger):
        line = f"{signal} RSI(14)"
        if value is not None and day:
            line += f" | {value:.1f} ({day} 미국 판단)"
        self.add(None, line)
        self.add(None, f"매도 기준 | {arm:.0f} 이상 도달 후 {trigger:.0f} 이하")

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
        if len(labels) > 1 and len(texts) == 1 and "주 × " not in rows[0][1]:
            # 모든 계좌가 같은 결과(예: 같은 오류, 같은 '신호 없음')이면 한 줄로 합칩니다.
            lines.append(f"→ {rows[0][1]}")
        else:
            lines += [f"{label} | {text}" for label, text in rows]
        return "\n".join(lines)
