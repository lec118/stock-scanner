"""Monthly SMA10 (±3% hysteresis band) trend-transition strategy with PF >= 5 quality gate.

Empirical 12-year KRX full-market study (2,437 stocks >= 2Y listed):
  - Monthly SMA10 ±3% band eliminates ~40% of whipsaws vs raw SMA10.
  - Stocks with historical PF >= 5.0 (n >= 3 trades) share clear liquidity/financial DNA:
    KRX mcap >= 5,000억, monthly value >= 1,000억 (~50억/day), operating profit > 0,
    3Y revenue growth > 0, PBR >= 1.0, foreign ownership >= 5.0%.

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

POLICY = 'MONTHLY_SMA10_V1_PF5'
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
    """Lazy Naver annual financials + integration metrics for KRX PF>=5 quality filter."""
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


def simulate_monthly_sma10(
    closes: list[float], *, period: int = 10, band: float = 0.03, fee: float = 0.0023,
) -> dict[str, object]:
    """Deterministic SMA10 ±band state machine over completed monthly closes."""
    n = len(closes)
    state = False
    prev_state = False
    in_pos = False
    entry = 0.0
    closed_rets: list[float] = []
    latest_sma = 0.0

    for i in range(period - 1, n):
        m = math.fsum(closes[i - period + 1:i + 1]) / period
        latest_sma = m
        prev_state = state
        if not state and closes[i] > m * (1.0 + band):
            state = True
        elif state and closes[i] < m * (1.0 - band):
            state = False

        if state and not in_pos:
            in_pos = True
            entry = closes[i]
        elif not state and in_pos:
            in_pos = False
            closed_rets.append(closes[i] / entry - 1.0 - fee)

    wins = [r for r in closed_rets if r > 0]
    losses = [r for r in closed_rets if r <= 0]
    gp = math.fsum(wins)
    gl = -math.fsum(losses)
    pf = (gp / gl) if gl > 0 else (99.9 if gp > 0 else 0.0)
    wr = (len(wins) / len(closed_rets) * 100.0) if closed_rets else 0.0
    return dict(
        prev_state=prev_state,
        state=state,
        sma10=latest_sma,
        trades=len(closed_rets),
        pf=pf,
        wr=wr,
    )


def check_krx_financials(fin: dict[str, float] | None, cfg: dict) -> tuple[bool, str]:
    """Verify the PF >= 5 KRX fundamental DNA (fail closed if unavailable)."""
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
    """Evaluate completed monthly bars for SMA10 ±band transition + PF>=5 quality gate."""
    cfg = config or {}
    raw_ints = (cfg.get('sma_period', 10), cfg.get('min_months', 24), cfg.get('min_trades', 3))
    raw_floats = (cfg.get('band', 0.03), cfg.get('min_pf', 5.0))
    if any(isinstance(v, bool) for v in raw_ints + raw_floats):
        return None, 'INVALID_PARAMETERS'
    period, min_months, min_trades = (int(v) for v in raw_ints)
    band, min_pf = (float(v) for v in raw_floats)
    alert_up = bool(cfg.get('alert_up', True))
    alert_down = bool(cfg.get('alert_down', True))

    if (period < 2 or min_months < period + 2 or min_trades < 0
            or not math.isfinite(band) or not 0.0 <= band <= 0.2
            or not math.isfinite(min_pf) or min_pf < 0.0):
        return None, 'INVALID_PARAMETERS'
    if len(completed_monthly) < min_months:
        return None, 'SHORT_MONTHLY_HISTORY'

    closes = [b.close for b in completed_monthly]
    if any(not math.isfinite(c) or c <= 0 for c in closes):
        return None, 'INVALID_MONTHLY_PRICES'

    us = is_us(symbol)
    fee = 0.0015 if us else 0.0023
    sim = simulate_monthly_sma10(closes, period=period, band=band, fee=fee)

    prev_state = bool(sim['prev_state'])
    state = bool(sim['state'])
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

    trades = int(sim['trades'])
    pf = float(sim['pf'])
    if trades < min_trades:
        return None, 'TOO_FEW_TRADES'
    if pf < min_pf:
        return None, 'PF_BELOW_MIN'

    # Liquidity check over last 12 completed months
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
    sma10 = float(sim['sma10'])
    gap_pct = (latest.close / sma10 - 1.0) if sma10 > 0 else 0.0
    ev_dict = dict(
        policy=POLICY,
        basis_month=f'{latest.timestamp.year:04d}-{latest.timestamp.month:02d}',
        monthly_close=latest.close,
        sma10=sma10,
        sma10_gap_pct=gap_pct,
        band=band,
        hist_pf=pf,
        hist_trades=trades,
        hist_wr=float(sim['wr']),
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
