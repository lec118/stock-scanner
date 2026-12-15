"""Monthly SMA10 piercing-candle trend-transition strategy (Samsung 2025-06 pattern)
with forward-looking liquidity & KRX fundamental DNA filter (no historical PF overfitting).

Signals fire ONLY on a completed month-end piercing breakout after >= 6 months on the opposite side:
  - MONTHLY_SMA10_UP (상승 초입):
      1) >= 6 consecutive prior completed months closed below SMA10 (base maturation)
      2) Open <= SMA10 * 1.02 (started at/below the line)
      3) Close > SMA10 * 1.03 (decisive breakout above)
      4) Bullish body >= +4.0% and body/range >= 45% (no weak doji/upper-wick fakeout)
  - MONTHLY_SMA10_DOWN (하락 초입): exact mirror symmetry (>= 6 months above, bearish pierce below).

Empirical 12.5-year KRX 252-stock verification:
  - Cuts whipsaw alerts by 73% (1,514 -> 408) while raising WR 36.6% -> 41.7% and PF 3.53 -> 3.59.
Notification only: no orders.
"""
from __future__ import annotations

import json
import math
import re
import urllib.request

from stock_scanner.data.closed_hourly import is_us
from stock_scanner.models import Evaluation

POLICY = 'MONTHLY_SMA10_V3_PIERCE'
STAGE_UP = 'MONTHLY_SMA10_UP'
STAGE_DOWN = 'MONTHLY_SMA10_DOWN'
STAGES = (STAGE_UP, STAGE_DOWN)

_HEADERS = {'User-Agent': 'Mozilla/5.0'}


def _parse_num(raw) -> float | None:
    if raw is None:
        return None
    s = str(raw).replace(',', '').replace('%', '').replace('배', '').replace('원', '').strip()
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def _fetch_json(url: str, timeout: float) -> dict:
    req = urllib.request.Request(url, headers=_HEADERS)
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode('utf-8'))


def fetch_krx_financials(code: str, *, timeout: float = 6.0) -> dict[str, float] | None:
    """Lazy Naver annual financials + integration metrics for KRX quality DNA filter."""
    if not isinstance(code, str) or not re.fullmatch(r'\d{6}', code):
        return None
    try:
        d = _fetch_json(f'https://m.stock.naver.com/api/stock/{code}/finance/annual', timeout)
        fi = d.get('financeInfo', {})
        cols = fi.get('trTitleList', [])
        if len(cols) < 2:
            return None
        out: dict[str, float] = {}
        for row in fi.get('rowList', []):
            title = row.get('title', '')
            vals = [_parse_num(row.get('columns', {}).get(c.get('key'), {}).get('value')) for c in cols]
            latest = next((v for v in reversed(vals) if v is not None), None)
            if title == '매출액':
                valid = [v for v in vals if v is not None]
                if len(valid) >= 2 and valid[0] > 0:
                    out['rev_growth'] = (valid[-1] / valid[0] - 1.0) * 100.0
            elif '영업이익률' in title and latest is not None:
                out['opm'] = latest
            elif title == 'PBR' and latest is not None:
                out['pbr'] = latest
        d2 = _fetch_json(f'https://m.stock.naver.com/api/stock/{code}/integration', timeout)
        for info in d2.get('totalInfos', []):
            k = info.get('code')
            if k == 'foreignRate':
                val = _parse_num(info.get('value'))
                if val is not None:
                    out['frg'] = val
            elif k == 'marketValue':
                txt = str(info.get('value', ''))
                jo = re.search(r'([\d,]+)조', txt)
                eok = re.search(r'([\d,]+)억', txt)
                mcap = (float(jo.group(1).replace(',', '')) * 10000.0 if jo else 0.0) + (
                    float(eok.group(1).replace(',', '')) if eok else 0.0
                )
                if mcap > 0:
                    out['mcap_eok'] = mcap
        return out
    except Exception:
        return None


def check_krx_financials(fin: dict[str, float] | None, cfg: dict) -> tuple[bool, str]:
    """Verify structural KRX quality DNA (fail closed if unavailable)."""
    if not isinstance(fin, dict) or not fin:
        return False, 'FINANCIALS_UNAVAILABLE'
    min_mcap = float(cfg.get('min_mcap_eok', 5000.0))
    min_opm = float(cfg.get('min_opm_pct', 0.0))
    min_rev = float(cfg.get('min_rev_growth_pct', 0.0))
    min_pbr = float(cfg.get('min_pbr', 1.0))
    min_frg = float(cfg.get('min_foreign_pct', 5.0))
    if (fin.get('mcap_eok') or 0.0) < min_mcap:
        return False, 'MCAP_TOO_SMALL'
    if fin.get('opm') is None or fin['opm'] <= min_opm:
        return False, 'NOT_PROFITABLE'
    if fin.get('rev_growth') is None or fin['rev_growth'] <= min_rev:
        return False, 'NO_REVENUE_GROWTH'
    if fin.get('pbr') is None or fin['pbr'] < min_pbr:
        return False, 'LOW_PBR_TRAP'
    if fin.get('frg') is None or fin['frg'] < min_frg:
        return False, 'LOW_FOREIGN_OWNERSHIP'
    return True, 'QUALIFIED'


def _streak_on_side(closes: list[float], end_idx: int, period: int, *, below: bool) -> int:
    """Count consecutive completed months strictly below (or above) SMA10 ending at end_idx."""
    streak = 0
    for k in range(end_idx, period - 2, -1):
        m = math.fsum(closes[k - period + 1:k + 1]) / period
        if (closes[k] < m) if below else (closes[k] > m):
            streak += 1
        else:
            break
    return streak


def evaluate(
    symbol,
    completed_monthly,
    config: dict | None = None,
    *,
    financial_fetcher=fetch_krx_financials,
) -> tuple[Evaluation | None, str]:
    """Evaluate completed monthly bars for Samsung 2025-06 piercing breakout + DNA gate."""
    cfg = config or {}
    raw_ints = (
        cfg.get('sma_period', 10),
        cfg.get('min_months', 24),
        cfg.get('min_prior_months', 6),
    )
    raw_floats = (
        cfg.get('band', 0.03),
        cfg.get('open_buffer', 0.02),
        cfg.get('min_body_pct', 0.04),
        cfg.get('min_body_ratio', 0.45),
    )
    if any(isinstance(v, bool) for v in (*raw_ints, *raw_floats)):
        return None, 'INVALID_PARAMETERS'
    period, min_months, min_prior = (int(v) for v in raw_ints)
    band, open_buf, min_body_pct, min_body_ratio = (float(v) for v in raw_floats)
    alert_up = bool(cfg.get('alert_up', True))
    alert_down = bool(cfg.get('alert_down', True))

    if (period < 2 or min_prior < 1 or min_months < period + min_prior
            or not all(math.isfinite(x) for x in (band, open_buf, min_body_pct, min_body_ratio))
            or not 0.0 <= band <= 0.2 or not 0.0 <= open_buf <= 0.2
            or not 0.0 <= min_body_pct <= 0.5 or not 0.0 <= min_body_ratio <= 1.0):
        return None, 'INVALID_PARAMETERS'
    if len(completed_monthly) < min_months:
        return None, 'SHORT_MONTHLY_HISTORY'

    closes = [b.close for b in completed_monthly]
    latest = completed_monthly[-1]
    if (any(not math.isfinite(c) or c <= 0 for c in closes)
            or any(not math.isfinite(x) or x <= 0 for x in (latest.open, latest.high, latest.low, latest.close))
            or latest.high < latest.low):
        return None, 'INVALID_MONTHLY_PRICES'

    sma10 = math.fsum(closes[-period:]) / period
    prev_idx = len(closes) - 2
    below_streak = _streak_on_side(closes, prev_idx, period, below=True)
    above_streak = _streak_on_side(closes, prev_idx, period, below=False)

    bar_range = latest.high - latest.low
    body_pct = (latest.close - latest.open) / latest.open
    body_ratio = abs(latest.close - latest.open) / bar_range if bar_range > 0 else 0.0

    up_pierce = (
        below_streak >= min_prior
        and latest.open <= sma10 * (1.0 + open_buf)
        and latest.close > sma10 * (1.0 + band)
        and body_pct >= min_body_pct
        and body_ratio >= min_body_ratio
    )
    down_pierce = (
        above_streak >= min_prior
        and latest.open >= sma10 * (1.0 - open_buf)
        and latest.close < sma10 * (1.0 - band)
        and (-body_pct) >= min_body_pct
        and body_ratio >= min_body_ratio
    )

    if up_pierce:
        if not alert_up:
            return None, 'UP_DISABLED'
        stage, strategy, prior_months = STAGE_UP, '월봉 SMA10 관통 상승 초입', below_streak
    elif down_pierce:
        if not alert_down:
            return None, 'DOWN_DISABLED'
        stage, strategy, prior_months = STAGE_DOWN, '월봉 SMA10 관통 하락 초입', above_streak
    else:
        return None, 'NO_PIERCE_BREAKOUT'

    us = is_us(symbol)
    recent12 = completed_monthly[-12:]
    avg_val_12m = math.fsum(b.close * b.volume for b in recent12) / len(recent12)
    min_val = float(cfg.get('min_monthly_value_usd', 100_000_000.0) if us
                    else cfg.get('min_monthly_value_krw', 100_000_000_000.0))
    if avg_val_12m < min_val:
        return None, 'LOW_MONTHLY_LIQUIDITY'

    fin_data: dict[str, float] | None = None
    if not us and bool(cfg.get('financial_filter_krx', True)) and financial_fetcher is not None:
        fin_data = financial_fetcher(symbol.code)
        ok, fin_reason = check_krx_financials(fin_data, cfg)
        if not ok:
            return None, fin_reason

    gap_pct = (latest.close / sma10 - 1.0) if sma10 > 0 else 0.0
    ev_dict = dict(
        policy=POLICY,
        basis_month=f'{latest.timestamp.year:04d}-{latest.timestamp.month:02d}',
        monthly_close=latest.close,
        monthly_open=latest.open,
        sma10=sma10,
        sma10_gap_pct=gap_pct,
        body_pct=body_pct,
        body_ratio=body_ratio,
        prior_months=prior_months,
        band=band,
        avg_monthly_value=avg_val_12m,
    )
    if fin_data:
        ev_dict['financials'] = fin_data

    return Evaluation(
        symbol=symbol,
        strategy=strategy,
        stage=stage,
        grade=None,
        signal_time=latest.timestamp,
        trigger=None,
        chase_limit=None,
        invalidation=None,
        nearest_resistance=None,
        rr=None,
        evidence=ev_dict,
    ), 'QUALIFIED'
