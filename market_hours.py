"""Regular trading hours for automatic orders."""

from datetime import datetime, timezone


class MarketStatusError(RuntimeError):
    pass


class MarketClosed(MarketStatusError):
    pass


def require_market_open(exchange, now=None):
    """Block orders unless the exchange calendar confirms regular hours."""
    minute = (now or datetime.now(timezone.utc)).replace(second=0, microsecond=0)
    try:
        from exchange_calendars import get_calendar

        is_open = get_calendar(exchange, side="left").is_open_on_minute(minute)
    except Exception as exc:
        raise MarketStatusError(f"{exchange} 정규장 개장 여부를 확인하지 못해 주문을 중단했습니다.") from exc
    if not is_open:
        raise MarketClosed(f"{exchange} 정규장 운영 시간이 아닙니다. 휴장 또는 정규장 시작 전·종료 후입니다.")
