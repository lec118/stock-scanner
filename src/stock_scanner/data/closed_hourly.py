"""Regular-session hourly data for daily alerts; never synthesize hours from days."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
import json

from stock_scanner.data.provider import DataUnavailable
from stock_scanner.data.validation import validate_bars
from stock_scanner.models import Bar, Symbol

US_MARKETS = frozenset({'NASDAQ', 'NYSE', 'AMEX'})
KST = timezone(timedelta(hours=9))


def is_us(symbol: Symbol) -> bool:
    return symbol.market.upper() in US_MARKETS


def market_zone(symbol: Symbol):
    # No fixed-EDT fallback: a missing timezone database must not shift the signal.
    return ZoneInfo('America/New_York') if is_us(symbol) else KST


def session_bounds(symbol: Symbol, day: date) -> tuple[datetime, datetime]:
    zone = market_zone(symbol)
    opened, closed = (time(9, 30), time(16)) if is_us(symbol) else (time(9), time(15, 30))
    return datetime.combine(day, opened, zone), datetime.combine(day, closed, zone)


def expected_session(symbol: Symbol, now: datetime) -> date:
    """Weekday fallback; missing/holiday sessions are rejected, never substituted."""
    local = now.astimezone(market_zone(symbol))
    day = local.date()
    _, close = session_bounds(symbol, day)
    if local < close+timedelta(minutes=15):
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def full_hour_starts(symbol: Symbol, day: date) -> list[datetime]:
    opened, closed = session_bounds(symbol, day)
    return [opened+timedelta(hours=i) for i in range(6) if opened+timedelta(hours=i+1) <= closed]


def naver_hourly(provider, symbol: Symbol, as_of: date) -> list[Bar]:
    payload = provider._get(
        f'https://api.stock.naver.com/chart/domestic/item/{symbol.code}/minute60',
        {'startDateTime': f'{as_of-timedelta(days=35):%Y%m%d}0900',
         'endDateTime': f'{as_of:%Y%m%d}1530'},
    )
    try:
        raw = json.loads(payload)
        if not isinstance(raw, list):
            raise ValueError('non-list response')
        bars = []
        for item in raw:
            stamp = datetime.strptime(item['localDateTime'], '%Y%m%d%H%M%S').replace(tzinfo=KST)
            if stamp.date() > as_of or stamp not in full_hour_starts(symbol, stamp.date()):
                continue
            bars.append(Bar(symbol.code, '60m', stamp, float(item['openPrice']),
                            float(item['highPrice']), float(item['lowPrice']),
                            float(item['currentPrice']), float(item['accumulatedTradingVolume']),
                            source='naver:minute60'))
        return validate_bars(bars)
    except (ValueError, KeyError, TypeError) as exc:
        raise DataUnavailable('INVALID_NAVER_HOURLY_DATA') from exc


def yahoo_hourly(provider, symbol: Symbol, as_of: date) -> list[Bar]:
    ticker = symbol.code
    if ticker.endswith(('.O', '.N', '.A')):
        ticker = ticker.rsplit('.', 1)[0]
    # Reuse the existing public Yahoo transport, not an account/broker adapter.
    from urllib.parse import quote
    ticker = quote(ticker.replace('.', '-'), safe='')
    opened, cutoff = session_bounds(symbol, as_of)
    payload = provider._get(provider.CHART_URL.format(ticker=ticker), {
        'period1': int((opened-timedelta(days=35)).timestamp()),
        'period2': int(cutoff.timestamp()), 'interval': '60m', 'includePrePost': 'false',
    })
    try:
        item = json.loads(payload)['chart']['result'][0]
        if item.get('meta', {}).get('exchangeTimezoneName') != 'America/New_York':
            raise ValueError('unexpected exchange timezone')
        prices = item['indicators']['quote'][0]
        bars = []
        for i, value in enumerate(item['timestamp']):
            stamp = datetime.fromtimestamp(value, timezone.utc).astimezone(market_zone(symbol))
            if stamp > cutoff or stamp not in full_hour_starts(symbol, stamp.date()):
                continue
            o, h, l, c, v = (prices[key][i] for key in ('open', 'high', 'low', 'close', 'volume'))
            if None in (o, h, l, c, v):
                continue  # continuity is enforced by the confirmation gate
            bars.append(Bar(symbol.code, '60m', stamp, float(o), float(h), float(l),
                            float(c), float(v), source='yahoo:60m'))
        return validate_bars(bars)
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise DataUnavailable('INVALID_YAHOO_HOURLY_DATA') from exc
