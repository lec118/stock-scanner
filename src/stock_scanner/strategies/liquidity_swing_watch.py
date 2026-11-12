"""Causal, symmetric swing-failure levels. OHLC proxies, not actual resting orders.

Two rules only: (1) a three-bar swing confirmed by the close of the bar after it,
(2) a later bar pierces that swing with its wick and closes back inside.
"""
from dataclasses import dataclass

# Standalone core also vendored by stock_scanner. Stock adapters use sequential
# trading-bar indices on this synthetic clock; never calendar-day subtraction.
HOUR_MS = 3_600_000


def wick_contains_level(opening, high, low, close, price, *, short=False):
    return max(opening,close)<price<high if short else low<price<min(opening,close)

POLICY = 'SWING_FAILURE_LEVEL_V3'


@dataclass(frozen=True)
class Parameters:
    min_age: int = 4
    max_age: int = 24
    radius: int = 1


def valid_parameters(p):
    return (isinstance(p, Parameters)
            and all(type(v) is int for v in (p.min_age, p.max_age, p.radius))
            and 1 <= p.radius <= 4 and p.radius+1 <= p.min_age <= p.max_age <= 168)


def intact_levels(bars, *, short=False, p=Parameters()):
    """Every confirmed swing in the window that no later closed bar has breached.

    The swing bar's extreme must be strictly beyond its neighbours on both sides;
    the right-hand neighbours are CLOSED bars before the signal. Candle shape and
    follow-through size are not judged. A swing already pierced or closed through
    is spent: its stops were taken, so it cannot fire again after a restart.
    """
    if not valid_parameters(p):
        return None, 'INVALID_LEVEL_PARAMETERS'
    signal_index = len(bars)-1
    if signal_index < p.max_age+p.radius:
        return None, 'SHORT_LEVEL_HISTORY'
    levels = []
    for i in range(signal_index-p.max_age, signal_index-p.min_age+1):
        b=bars[i]
        price=b.high if short else b.low
        neighbours=[x.high if short else x.low for x in bars[i-p.radius:i]+bars[i+1:i+p.radius+1]]
        if b.high <= b.low or not all(price > v if short else price < v for v in neighbours):
            continue
        if any((x.high > price or x.close >= price) if short
               else (x.low < price or x.close <= price) for x in bars[i+1:signal_index]):
            continue
        levels.append(_level(bars, i, p, short))
    return (levels, 'QUALIFIED') if levels else (None, 'NO_INTACT_SWING')


def _level(bars, i, p, short):
    b=bars[i]
    return dict(level_policy=POLICY, price=b.high if short else b.low, anchor_ms=b.time,
        confirmed_ms=bars[i+p.radius].time+HOUR_MS, anchor_open=b.open, anchor_high=b.high,
        anchor_low=b.low, anchor_close=b.close, side='HIGH' if short else 'LOW')


def window_extreme_sweep(bars, *, short=False, p=Parameters()):
    """Original rule: the last bar wicks through the window's absolute extreme and closes back inside.

    Unlike swept_level this does not look at the bars after the window, so an
    extreme already pierced in the last few bars can fire again (a re-sweep).
    Callers opt in explicitly; it is not part of the swing-failure rule.
    """
    if not valid_parameters(p):
        return None, 'INVALID_LEVEL_PARAMETERS'
    signal_index = len(bars)-1
    if signal_index < p.max_age+p.radius:
        return None, 'SHORT_LEVEL_HISTORY'
    window = range(signal_index-p.max_age, signal_index-p.min_age+1)
    # Newest bar on equal prices; a zero-range bar is invalid data, not a level.
    i = min(window, key=lambda k: (-bars[k].high if short else bars[k].low, -k))
    b, anchor = bars[-1], bars[i]
    price = anchor.high if short else anchor.low
    if anchor.high <= anchor.low or not wick_contains_level(b.open,b.high,b.low,b.close,price,short=short):
        return None, 'NO_WINDOW_EXTREME_SWEEP'
    return dict(_level(bars, i, p, short), kind='WINDOW_EXTREME'), 'QUALIFIED'


def swept_level(bars, *, short=False, p=Parameters()):
    """Swing failure on the last bar: wick through any intact swing, close back inside.

    When one bar takes several swings, report the outermost (deepest stops taken),
    newest on equal prices. The choice is deterministic and adds no extra gate.
    """
    levels,reason=intact_levels(bars,short=short,p=p)
    if levels is None:
        return None,reason
    b=bars[-1]
    swept=[x for x in levels if wick_contains_level(b.open,b.high,b.low,b.close,x['price'],short=short)]
    if not swept:
        return None,'NO_SWING_WICK_SWEEP'
    chosen=min(swept,key=lambda x:(-x['price'] if short else x['price'],-x['anchor_ms']))
    return dict(chosen,candidate_count=len(levels),swept_count=len(swept)),'QUALIFIED'


def evidence_valid(record, *, short=False):
    """Reject missing/stale/malformed cached evidence; not a substitute for replay."""
    e=record.get('liquidity_level')
    if not isinstance(e,dict) or e.get('level_policy')!=POLICY or e.get('side')!=('HIGH' if short else 'LOW'):
        return False
    keys=('price','anchor_open','anchor_high','anchor_low','anchor_close')
    if not all(type(e.get(k)) in (int,float) and e[k]==e[k] and 0<e[k]<float('inf') for k in keys):
        return False
    anchor,confirmed,signal=e.get('anchor_ms'),e.get('confirmed_ms'),record.get('evaluated_bar_ms')
    if not all(type(v) is int and v%HOUR_MS==0 for v in (anchor,confirmed,signal)):
        return False
    p=Parameters()
    if not (p.min_age*HOUR_MS <= signal-anchor <= p.max_age*HOUR_MS
            and confirmed==anchor+(p.radius+1)*HOUR_MS and confirmed<=signal):
        return False
    o,h,l,c=(e[k] for k in ('anchor_open','anchor_high','anchor_low','anchor_close'))
    if not l<=min(o,c)<=max(o,c)<=h or h==l:
        return False
    return (e['price']==(h if short else l)
            and e['price']==record.get('resistance' if short else 'support'))
