"""Causal, symmetric wick/reaction levels. OHLC proxies, not actual resting orders."""
from dataclasses import dataclass
import math

# Standalone core also vendored by stock_scanner. Stock adapters use sequential
# trading-bar indices on this synthetic clock; never calendar-day subtraction.
HOUR_MS = 3_600_000


def atr(bars):
    tail=bars[-15:]
    if len(tail)<15:return 0.
    return math.fsum(max(b.high-b.low,abs(b.high-a.close),abs(b.low-a.close))
                     for a,b in zip(tail,tail[1:]))/14


def wick_contains_level(opening, high, low, close, price, *, short=False):
    return max(opening,close)<price<high if short else low<price<min(opening,close)

POLICY = 'WICK_REACTION_LEVEL_V1'


@dataclass(frozen=True)
class Parameters:
    min_age: int = 4
    max_age: int = 24
    radius: int = 2
    min_wick_fraction: float = .35
    min_reaction_atr: float = .5
    cluster_atr: float = .15


def valid_parameters(p):
    return (isinstance(p, Parameters)
            and all(type(v) is int for v in (p.min_age, p.max_age, p.radius))
            and 1 <= p.radius <= 4 and p.radius+1 <= p.min_age <= p.max_age <= 168
            and all(type(v) in (int, float) and math.isfinite(v)
                    for v in (p.min_wick_fraction, p.min_reaction_atr, p.cluster_atr))
            and .1 <= p.min_wick_fraction <= .8 and 0 < p.min_reaction_atr <= 3
            and 0 <= p.cluster_atr <= .5)


def _wick(bar, short):
    return bar.high-max(bar.open, bar.close) if short else min(bar.open, bar.close)-bar.low


def select_level(bars, *, short=False, p=Parameters()):
    """Select BEFORE inspecting the signal: nearest intact level to previous close.

    Anchor confirmation and reaction use only radius following CLOSED bars.
    First subsequent breach consumes a level, even if another gate rejected it.
    Equal/near anchors are grouped deterministically, taking the outer extreme.
    """
    if not valid_parameters(p):
        return None, 'INVALID_LEVEL_PARAMETERS'
    signal_index = len(bars)-1
    if signal_index < p.max_age+p.radius+14:
        return None, 'SHORT_LEVEL_HISTORY'
    candidates = []
    for i in range(signal_index-p.max_age, signal_index-p.min_age+1):
        b=bars[i]
        left, right=bars[i-p.radius:i], bars[i+1:i+p.radius+1]
        price=b.high if short else b.low
        values=[x.high if short else x.low for x in left+right]
        # Allow equal-low/high clusters, but not a wholly flat plateau.
        pivot=(price >= max(values) and price > min(values) if short
               else price <= min(values) and price < max(values))
        span=b.high-b.low
        wick=_wick(b,short)
        if not pivot or span <= 0 or wick < span*p.min_wick_fraction or wick < abs(b.close-b.open):
            continue
        scale=atr(bars[:i+1])
        response=min(x.close for x in right) if short else max(x.close for x in right)
        reaction=b.close-response if short else response-b.close
        if scale <= 0 or reaction < scale*p.min_reaction_atr:
            continue
        # Never revive a previously swept/broken level after a filter failure or restart.
        intervening=bars[i+1:signal_index]
        if any((x.high > price or x.close >= price) if short
               else (x.low < price or x.close <= price) for x in intervening):
            continue
        candidates.append(dict(level_policy=POLICY, price=price, anchor_ms=b.time,
            confirmed_ms=right[-1].time+HOUR_MS, anchor_open=b.open, anchor_high=b.high,
            anchor_low=b.low, anchor_close=b.close, wick_fraction=wick/span,
            reaction_close=response, reaction_atr=reaction/scale, atr=scale,
            side='HIGH' if short else 'LOW'))
    if not candidates:
        return None, 'NO_INTACT_WICK_SWING'
    # Deterministic fixed-representative grouping, no chaining distant levels together.
    groups=[]
    for c in sorted(candidates,key=lambda c: (-c['price'] if short else c['price'], -c['anchor_ms'])):
        if not any(abs(c['price']-g['price']) <= p.cluster_atr*g['atr'] for g in groups):
            groups.append(c)
    previous_close=bars[-2].close
    chosen=min(groups,key=lambda c:(abs(previous_close-c['price']),-c['anchor_ms']))
    return dict(chosen, candidate_count=len(candidates), distinct_levels=len(groups)), 'QUALIFIED'


def swept_level(bars, *, short=False, p=Parameters()):
    level,reason=select_level(bars,short=short,p=p)
    if level is None:
        return None,reason
    b=bars[-1]
    if not wick_contains_level(b.open,b.high,b.low,b.close,level['price'],short=short):
        return None,'NO_SELECTED_LEVEL_WICK_SWEEP'
    return level,'QUALIFIED'


def evidence_valid(record, *, short=False):
    """Reject missing/stale/malformed cached evidence; not a substitute for replay."""
    e=record.get('liquidity_level')
    if not isinstance(e,dict) or e.get('level_policy')!=POLICY or e.get('side')!=('HIGH' if short else 'LOW'):
        return False
    keys=('price','anchor_open','anchor_high','anchor_low','anchor_close','reaction_close','atr')
    if not all(type(e.get(k)) in (int,float) and math.isfinite(e[k]) and e[k]>0 for k in keys):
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
    wick=h-max(o,c) if short else min(o,c)-l
    reaction=c-e['reaction_close'] if short else e['reaction_close']-c
    return (e['price']==(h if short else l)
            and e['price']==record.get('resistance' if short else 'support')
            and wick>=(h-l)*p.min_wick_fraction and wick>=abs(c-o)
            and reaction>=e['atr']*p.min_reaction_atr)
