"""Notification-only daily recovery / SMA200 bounce with closed-hour EMA9 gate."""
from datetime import timedelta
from decimal import Decimal
import math

from stock_scanner.data.closed_hourly import full_hour_starts, is_us, market_zone, session_bounds
from stock_scanner.data.provider import DataUnavailable
from stock_scanner.indicators import ema, sma
from stock_scanner.models import Evaluation
from stock_scanner.strategies.common import krx_tick_size

POLICY = 'DAILY_RECOVERY_V1'
RECOVERY, BOUNCE = 'DAILY_RECOVERY', 'DAILY_200_BOUNCE'
STAGES = (RECOVERY, BOUNCE)


def valid_prices(bar, *, require_volume=True):
    values = (bar.open, bar.high, bar.low, bar.close, bar.volume)
    return (all(type(v) in (float, int) and math.isfinite(v) for v in values)
            and min(values[:4]) > 0 and (bar.volume > 0 if require_volume else bar.volume >= 0)
            and bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high)


def closed_daily(symbol, rows, day, now):
    """No current unfinished day, duplicate sessions, or silent stale-day fallback."""
    _, cutoff = session_bounds(symbol, day)
    if now < cutoff+timedelta(minutes=15):
        raise DataUnavailable('DAILY_NOT_CLOSED')
    completed = [r for r in rows if r.timestamp.astimezone(market_zone(symbol)).date() <= day]
    if (len(completed) < 202 or any(not r.is_complete or not valid_prices(r)
                                  or r.symbol != symbol.code or r.timeframe != '1d' for r in completed)):
        raise DataUnavailable('INVALID_OR_SHORT_DAILY_DATA')
    dates = [r.timestamp.astimezone(market_zone(symbol)).date() for r in completed]
    if dates[-1] != day or any(a >= b for a, b in zip(dates, dates[1:])):
        raise DataUnavailable('STALE_OR_DUPLICATE_DAILY_DATA')
    return completed


def structures(symbol, daily, config):
    """Daily input already validated/closed; evaluate two independent events."""
    latest, previous = daily[-1], daily[-2]
    closes = [r.close for r in daily]
    s200 = sma(closes, 200)
    window = daily[-25:-4]  # 4..24 trading bars before the signal, inclusive
    low = min(r.low for r in window)
    anchor = next(r for r in reversed(window) if r.low == low)
    slope = (latest.close-daily[-201].close)/200
    found, reasons = [], {}

    def event(stage, **evidence):
        return Evaluation(symbol=symbol, strategy='회복' if stage == RECOVERY else '200반등',
                          stage=stage, grade=None, signal_time=latest.timestamp,
                          trigger=None, chase_limit=None, invalidation=None, nearest_resistance=None, rr=None,
                          evidence=dict(policy=POLICY, daily_basis_date=latest.timestamp.date().isoformat(),
                                        daily_close=latest.close, sma200=s200[-1], **evidence))

    reason = ('NO_LOW_SWEEP_RECLAIM' if not latest.low < low < latest.close else
              'SMA200_NOT_RISING' if slope <= 0 else 'QUALIFIED')
    reasons[RECOVERY] = reason
    if reason == 'QUALIFIED':
        found.append(event(RECOVERY, support=low, support_date=anchor.timestamp.date().isoformat(), sma200_slope=slope))

    near = float(config.get('near_sma200_fraction', .003))
    if not math.isfinite(near) or not 0 <= near <= .01:
        raise ValueError('near_sma200_fraction must be 0..0.01')
    # KRX reuses the existing stock tick ladder. US defaults to strict engulfing:
    # these providers do not supply a verified per-symbol minimum price increment.
    tick = float(config.get('us_tick_size', 0)) if is_us(symbol) else krx_tick_size(previous.close)
    if not math.isfinite(tick) or tick < 0:
        raise ValueError('invalid engulfing tick')
    engulf = (previous.close < previous.open and latest.close > latest.open
              and latest.close >= previous.open
              and Decimal(str(latest.open)) <= Decimal(str(previous.close))+Decimal(str(tick)))
    touch = next((i for i in range(len(daily)-1, len(daily)-4, -1)
                  if daily[i].high >= s200[i] and daily[i].low <= s200[i]*(1+near)), None)
    reason = ('NO_SMA200_TOUCH' if touch is None else 'NO_BULLISH_ENGULFING' if not engulf else
              'CLOSE_BELOW_SMA200' if latest.close <= s200[-1] else 'QUALIFIED')
    reasons[BOUNCE] = reason
    if reason == 'QUALIFIED':
        found.append(event(BOUNCE, touch_date=daily[touch].timestamp.date().isoformat(),
                           touch_sma200=s200[touch], engulf_open_tolerance=tick))
    return found, reasons


def hourly_confirmation(symbol, rows, daily, *, minimum=30):
    """Last full regular-session hour of the daily signal; no partial closing bars.

    Observed daily sessions define market gaps. All full hours in the selected
    30-bar tail must exist (Naver caps recent native hourly history). EMA9 is
    seeded consistently from these 30 closes; volume is not an EMA input.
    Never use next-day bars to revive a failed signal.
    """
    day = daily[-1].timestamp.astimezone(market_zone(symbol)).date()
    last_start = full_hour_starts(symbol, day)[-1]
    selected = [r for r in rows if r.timestamp <= last_start
                and r.timestamp in full_hour_starts(symbol, r.timestamp.astimezone(market_zone(symbol)).date())]
    if (len(selected) < minimum or any(not r.is_complete or r.is_short_session_bar
                or not valid_prices(r, require_volume=False) or r.symbol != symbol.code or r.timeframe != '60m' for r in selected)):
        raise DataUnavailable('INVALID_OR_SHORT_HOURLY_DATA')
    stamps = [r.timestamp for r in selected]
    if any(a >= b for a, b in zip(stamps, stamps[1:])) or stamps[-1] != last_start:
        raise DataUnavailable('STALE_OR_DUPLICATE_HOURLY_DATA')
    expected = [stamp for d in daily for stamp in full_hour_starts(symbol, d.timestamp.astimezone(market_zone(symbol)).date())
                if stamps[-minimum] <= stamp <= last_start]
    if stamps[-minimum:] != expected:
        raise DataUnavailable('MISSING_HOURLY_BARS')
    # Detect inconsistent adjusted/unadjusted vendors or corrupt same-day quotes.
    signal = daily[-1]
    if any(r.low < signal.low*.9999 or r.high > signal.high*1.0001
           for r in selected if r.timestamp.astimezone(market_zone(symbol)).date() == day):
        raise DataUnavailable('DAILY_HOURLY_PRICE_MISMATCH')
    fast = ema([r.close for r in selected[-minimum:]], 9)[-1]
    return dict(qualified=selected[-1].close > fast, close=selected[-1].close, ema9=fast,
                bar_start=last_start.isoformat(), confirmed_at=(last_start+timedelta(hours=1)).isoformat())
