"""Monthly SMA10 (±3% hysteresis band) trend-transition strategy with structural DNA filter.

Applies ONLY the forward-looking structural & fundamental characteristics of
high-PF trend leaders discovered in the 2,437-stock KRX study (no per-stock
historical PF overfitting gate):
  - Listed >= 24 completed months
  - Liquidity: 12M avg monthly value >= 1,000억 KRW (~50억/day) or >= $100M USD
  - KRX fundamental DNA (lazy-fetched only after a monthly transition):
    mcap >= 5,000억, operating profit margin > 0%, 3Y revenue growth > 0%,
    PBR >= 1.0 (avoid value traps), foreign ownership >= 5.0%.

Signals fire ONLY on a completed month-end transition:
  - MONTHLY_SMA10_UP:   prior state DOWN/FLAT -> latest completed close > SMA10 * (1 + band)
  - MONTHLY_SMA10_DOWN: prior state UP        -> latest completed close < SMA10 * (1 - band)
Notification only: no orders.
"""
from __future__ import annotations

import json
import math
import re
import urllib.request

from stock_scanner.data.closed_hourly import is_us
from stock_scanner.models import Evaluation

POLICY = 'MONTHLY_SMA10_V2_DNA'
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


def monthly_sma10_state(
    closes: list[float], *, period: int = 10, band: float = 0.03,
) -> tuple[bool, bool, float]:
    """Deterministic SMA10 ±band state machine over completed monthly closes.

    Returns (prev_state, curr_state, latest_sma10).
    """
    state = False
    prev_state = False
    latest_sma = 0.0
    for i in range(period - 1, len(closes)):
        m = math.fsum(closes[i - period + 1:i + 1]) / period
        latest_sma = m
        prev_state = state
        if not state and closes[i] > m * (1.0 + band):
            state = True
        elif state and closes[i] < m * (1.0 - band):
            state = False
    return prev_state, state, latest_sma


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


def evaluate(
    symbol,
    completed_monthly,
    config: dict | None = None,
    *,
    financial_fetcher=fetch_krx_financials,
) -> tuple[Evaluation | None, str]:
    """Evaluate completed monthly bars for SMA10 ±band transition + structural DNA gate."""
    cfg = config or {}
    raw_ints = (cfg.get('sma_period', 10), cfg.get('min_months', 24))
    raw_band = cfg.get('band', 0.03)
    if any(isinstance(v, bool) for v in (*raw_ints, raw_band)):
        return None, 'INVALID_PARAMETERS'
    period, min_months = (int(v) for v in raw_ints)
    band = float(raw_band)
    alert_up = bool(cfg.get('alert_up', True))
    alert_down = bool(cfg.get('alert_down', True))

    if period < 2 or min_months < period + 2 or not math.isfinite(band) or not 0.0 <= band <= 0.2:
        return None, 'INVALID_PARAMETERS'
    if len(completed_monthly) < min_months:
        return None, 'SHORT_MONTHLY_HISTORY'

    closes = [b.close for b in completed_monthly]
    if any(not math.isfinite(c) or c <= 0 for c in closes):
        return None, 'INVALID_MONTHLY_PRICES'

    prev_state, state, sma10 = monthly_sma10_state(closes, period=period, band=band)
    if state and not prev_state:
        if not alert_up:
            return None, 'UP_DISABLED'
        stage, strategy = STAGE_UP, '월봉 SMA10 상승 초입'
    elif not state and prev_state:
        if not alert_down:
            return None, 'DOWN_DISABLED'
        stage, strategy = STAGE_DOWN, '월봉 SMA10 하락 초입'
    else:
        return None, 'NO_TRANSITION'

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

    latest = completed_monthly[-1]
    gap_pct = (latest.close / sma10 - 1.0) if sma10 > 0 else 0.0
    ev_dict = dict(
        policy=POLICY,
        basis_month=f'{latest.timestamp.year:04d}-{latest.timestamp.month:02d}',
        monthly_close=latest.close,
        sma10=sma10,
        sma10_gap_pct=gap_pct,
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
