from __future__ import annotations

import html
import math
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from stock_scanner.models import Evaluation, Symbol

KST = timezone(timedelta(hours=9), name="KST")


def stock_url(symbol: Symbol) -> str:
    if symbol.market.upper() in ("NASDAQ", "NYSE", "AMEX"):
        clean = symbol.code
        if clean.endswith((".O", ".N", ".A")):
            clean = clean.rsplit(".", 1)[0]
        clean = clean.replace(".", "-")
        return f"https://finance.yahoo.com/quote/{quote(clean, safe='')}"
    clean = symbol.code
    return f"https://m.stock.naver.com/domestic/stock/{quote(clean, safe='')}/total"


def _number(value: object, digits: int = 2, prefix: str = "") -> str:
    if value is None:
        return "-"
    try:
        formatted = f"{float(value):,.{digits}f}"
        return f"{prefix}{formatted}" if prefix else formatted
    except (TypeError, ValueError):
        return html.escape(str(value))


def render_summary(market: str, total_universe: int, valid_data: int, evaluations: int, timeframe: str = "daily") -> str:
    is_us = market.upper() in ("US", "NASDAQ", "NYSE")
    tf_lower = timeframe.lower()
    if tf_lower == 'daily-recovery':
        tf_label = '일봉 회복·200반등'
        flag = '🇺🇸' if is_us else '🇰🇷'
    elif tf_lower == "weekly":
        tf_label = "주봉 중기"
        flag = "🌊"
    elif tf_lower == "monthly":
        tf_label = "월봉 장기"
        flag = "🏛️"
    else:
        tf_label = "일봉 단기"
        flag = "🇺🇸" if is_us else "🇰🇷"

    label = f"{'🇺🇸 미국주식(US)' if is_us else '🇰🇷 국내주식(KRX)'} {tf_label}"
    if valid_data == 0:
        reason = "스캔 대상 종목이 없습니다" if total_universe == 0 else "시세 데이터 수집·검증 실패"
        return (
            f"⚠️ <b>[{label} 스캔 점검 필요]</b>\n"
            f"• 유니버스: <code>0/{total_universe}개 종목 점검</code>\n"
            f"• 상태: <b>{reason}</b>\n"
            "• 안내: 조건 부합 종목 0건으로 판단하지 않습니다. 스캐너 로그와 데이터 공급원을 확인하세요."
        )
    if evaluations > 0:
        status_text = f"🎯 <b>추천 종목 {evaluations}건 포착</b>"
    else:
        status_text = "💤 <b>조건 부합 종목 0건 (시장 관망)</b>"
    if 0 < valid_data < total_universe:
        status_text += "\n⚠️ 확인된 종목 기준 · 미확인 종목이 있어 전체 판단은 미완료"
    return (
        f"{flag} <b>[{label} 스캔 브리핑]</b>\n"
        f"• 유니버스: <code>{valid_data}/{total_universe}개 종목 점검</code>\n"
        f"• 상태: {status_text}\n"
        f"• 안내: <code>엄격한 프라이스 액션 기준 미달 시 불필요한 알림은 발송하지 않습니다.</code>"
    )


def _finite_number(value) -> float | None:
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def _fmt_price(value, *, us: bool) -> str:
    return _number(value, 2 if us else 0, '$' if us else '')


def _ema30_line_label(result: Evaluation, *, us: bool) -> str:
    e = getattr(result, 'evidence', None)
    if not isinstance(e, dict):
        return 'EMA30 우상향'
    change = _finite_number(e.get('day_change'))
    pct = f'{change:+.1%}' if change is not None else '-'
    return f'{_fmt_price(e.get("daily_close"), us=us)} · {pct}'


def _rsi2_line_label(result: Evaluation, *, us: bool) -> str:
    e = getattr(result, 'evidence', None)
    if not isinstance(e, dict):
        return 'RSI(2) 과매도'
    r2 = _finite_number(e.get('rsi2'))
    r2_txt = f'{r2:.1f}' if r2 is not None else '-'
    return f'{_fmt_price(e.get("daily_close"), us=us)} · RSI(2) {r2_txt} · 청산 SMA5 {_fmt_price(e.get("sma5"), us=us)}'


def _turtle_line_label(result: Evaluation, *, us: bool) -> str:
    e = getattr(result, 'evidence', None)
    if not isinstance(e, dict):
        return '20일 돌파'
    vr = _finite_number(e.get('vol_ratio'))
    vr_txt = f' · 거래대금 {vr:.1f}x' if vr is not None and vr > 0 else ''
    return (f'{_fmt_price(e.get("daily_close"), us=us)} · '
            f'20일고점 {_fmt_price(e.get("breakout_high"), us=us)} 돌파{vr_txt} · '
            f'청산 10일저점 {_fmt_price(e.get("exit_low"), us=us)}')


def _monthly_sma10_line_label(result: Evaluation, *, us: bool) -> str:
    e = getattr(result, 'evidence', None)
    if not isinstance(e, dict):
        return '월봉 SMA10 관통'
    close = _fmt_price(e.get('monthly_close'), us=us)
    s10 = _fmt_price(e.get('sma10'), us=us)
    gap = _finite_number(e.get('sma10_gap_pct'))
    gap_txt = f' ({gap:+.1%})' if gap is not None else ''
    extras = []
    body = _finite_number(e.get('body_pct'))
    if body is not None:
        extras.append(f'{"양봉" if body >= 0 else "음봉"} {body:+.1%}')
    pm = e.get('prior_months')
    if isinstance(pm, int) and not isinstance(pm, bool) and pm > 0:
        extras.append(f'{pm}개월 {"바닥" if result.stage == "MONTHLY_SMA10_UP" else "상승"}후')
    fin = e.get('financials') if isinstance(e.get('financials'), dict) else None
    if fin:
        mcap = _finite_number(fin.get('mcap_eok'))
        if mcap is not None:
            extras.append(f'시총 {mcap / 10000:.1f}조' if mcap >= 10000 else f'시총 {mcap:,.0f}억')
        rev = _finite_number(fin.get('rev_growth'))
        if rev is not None:
            extras.append(f'매출 {rev:+.0f}%')
        frg = _finite_number(fin.get('frg'))
        if frg is not None:
            extras.append(f'외인 {frg:.0f}%')
    else:
        val = _finite_number(e.get('avg_monthly_value'))
        if val is not None and val > 0:
            extras.append(f'월거래 ${val / 1e9:.1f}B' if us else f'월거래 {val / 1e8:,.0f}억')
    extra_txt = (' · ' + ' · '.join(extras)) if extras else ''
    return f'{close} · SMA10 {s10}{gap_txt}{extra_txt}'


def render_candidate_batch(market, day, results, total, valid, *, filtered=0, max_units=3800, max_per_strategy=None):
    """Compact, linked candidate list; split only at whole lines if necessary."""
    market_label = '🇺🇸 미국' if market == 'US' else '🇰🇷 국내'
    us = market == 'US'

    def item_line(row, detail):
        name = html.escape(row.symbol.name[:100])
        code = html.escape(row.symbol.code[:40])
        url = html.escape(stock_url(row.symbol), quote=True)
        return f'▫️ <a href="{url}">{name} ({code})</a> · {detail}'

    def _ev_num(row, key, default):
        e = getattr(row, 'evidence', None)
        val = _finite_number(e.get(key)) if isinstance(e, dict) else None
        return val if val is not None else default

    m_up = sorted(
        (r for r in results if r.stage == 'MONTHLY_SMA10_UP'),
        key=lambda r: (-_ev_num(r, 'avg_monthly_value', 0.0), r.symbol.code),
    )
    m_dn = sorted(
        (r for r in results if r.stage == 'MONTHLY_SMA10_DOWN'),
        key=lambda r: (-_ev_num(r, 'avg_monthly_value', 0.0), r.symbol.code),
    )
    rsi2_all = sorted(
        (r for r in results if r.stage == 'DAILY_RSI2_PULLBACK'),
        key=lambda r: (_ev_num(r, 'rsi2', 99.0), -_ev_num(r, 'avg20_value', 0.0), r.symbol.code),
    )
    turtle_all = sorted(
        (r for r in results if r.stage == 'DAILY_TURTLE_BREAKOUT'),
        key=lambda r: (-_ev_num(r, 'vol_ratio', 0.0), -_ev_num(r, 'avg20_value', 0.0), r.symbol.code),
    )
    cap = max_per_strategy if isinstance(max_per_strategy, int) and not isinstance(max_per_strategy, bool) and max_per_strategy > 0 else None
    rsi2_rows = rsi2_all[:cap] if cap else rsi2_all
    turtle_rows = turtle_all[:cap] if cap else turtle_all
    rsi2_title = f'📉 RSI(2) 눌림목 (상위 {len(rsi2_rows)}/{len(rsi2_all)})' if cap and len(rsi2_all) > cap else '📉 RSI(2) 눌림목'
    turtle_title = f'🐢 터틀 20일 돌파 (상위 {len(turtle_rows)}/{len(turtle_all)})' if cap and len(turtle_all) > cap else '🐢 터틀 20일 돌파'
    liquidity = sorted((r for r in results if r.stage == 'DAILY_RECOVERY'), key=lambda r: r.symbol.code)
    ema30_rows = sorted(
        (r for r in results if r.stage == 'DAILY_EMA30_RISE'),
        key=lambda r: (-_ev_num(r, 'day_change', 0.0), r.symbol.code),
    )
    groups = [
        ('🟢 월마감 추천 (상승 초입)', [item_line(r, _monthly_sma10_line_label(r, us=us)) for r in m_up],
         '※ 확정 월봉 SMA10 관통 돌파 · 매도 기준: SMA10 -3% 이탈'),
        ('🔴 월마감 경고 (하락 전환)', [item_line(r, _monthly_sma10_line_label(r, us=us)) for r in m_dn],
         '※ 확정 월봉 SMA10 -3% 관통 이탈 (대세 하락 전환)'),
        (rsi2_title, [item_line(r, _rsi2_line_label(r, us=us)) for r in rsi2_rows],
         '※ 매도: 일봉 종가 SMA5 위 회복 (또는 최대 10거래일)'),
        (turtle_title, [item_line(r, _turtle_line_label(r, us=us)) for r in turtle_rows],
         '※ 매도: 일봉 종가 직전 10거래일 저점 이탈 시'),
        ('🔵 유동성', [item_line(r, _swing_day_label(r)) for r in liquidity], None),
        ('📈 EMA30 우상향', [item_line(r, _ema30_line_label(r, us=us)) for r in ema30_rows], None),
    ]
    active_groups = [(title, rows, note) for title, rows, note in groups if rows]
    if results and not active_groups:
        return []  # only hidden rows: nothing to send

    lines = []
    if len(active_groups) == 1:
        title, rows, note = active_groups[0]
        header = f'<b>{title}</b> · {market_label} {day}\n'
        lines.extend(rows)
        if note:
            lines.append(note)
    elif len(active_groups) > 1:
        header = f'<b>{market_label} {day}</b>\n'
        for idx, (title, rows, note) in enumerate(active_groups):
            if idx > 0:
                lines.append('')
            lines.append(f'<b>{title}</b>')
            lines.extend(rows)
            if note:
                lines.append(note)
    else:
        header = f'<b>🔵 유동성</b> · {market_label} {day}\n'
    if not results:  # heartbeat only; with the heartbeat off an empty day sends nothing
        if valid == 0:
            lines.append('⚠️ 스캔 대상 없음' if total == 0 else '⚠️ 시세 데이터 수집·검증 실패')
        elif filtered:
            lines.append('후보 알림 설정으로 표시가 비활성화되어 있습니다.')
        else:
            lines.append('조건 부합 종목 0건')
    if valid < total:
        lines.append('⚠️ 일부 종목 데이터 미확인 · 확인된 종목만 표시')

    def units(text):
        return len(text.encode('utf-16-le')) // 2

    pages = []
    current = header
    for line in lines:
        if units(header + '\n' + line) > max_units:
            raise ValueError('Candidate report line exceeds safe message size')
        if units(current + '\n' + line) > max_units:
            pages.append(current)
            current = header
        current += '\n' + line
    pages.append(current)
    if len(pages) > 1:
        pages = [f'{page}\n({index+1}/{len(pages)})' for index,page in enumerate(pages)]
    return pages



def _swing_day_label(result: Evaluation) -> str:
    evidence=getattr(result,'evidence',None)
    value=evidence.get('support_date') if isinstance(evidence,dict) else None
    try:
        day=datetime.strptime(value,'%Y-%m-%d').date()
        return f'스윕 저점 {day:%Y-%m-%d}'
    except (ValueError,TypeError):
        return '스윕 저점 거래일 확인 불가'


def render_daily_recovery(result: Evaluation) -> str:
    symbol, e = result.symbol, result.evidence
    us = symbol.market.upper() in ('NASDAQ', 'NYSE', 'AMEX')
    title = '회복' if result.stage == 'DAILY_RECOVERY' else '200반등'
    level_line=(_swing_day_label(result) if result.stage=='DAILY_RECOVERY' else
                '일봉 SMA200 '+_number(e.get('sma200'),2 if us else 0,'$' if us else ''))
    hourly = e['hourly']
    stamp = datetime.fromisoformat(hourly['confirmed_at'])
    return '\n'.join([
        f'<b>↗️ {title} · 일봉</b>',
        f'<a href="{html.escape(stock_url(symbol), quote=True)}">{html.escape(symbol.name)} ({html.escape(symbol.code)})</a>',
        f'• {"미국" if us else "국내"} · {result.signal_time:%Y-%m-%d} 확정 일봉',
        f'• {level_line}',
        '• 확정 1시간 종가 > EMA9 ✅',
        f'• 1시간 확인: {stamp:%m-%d %H:%M} {"미 동부" if us else "KST"}',
        '※ 차트 확인용 · 자동매매·손익 보장 없음',
    ])


def render_ema30_rise(result: Evaluation) -> str:
    symbol = result.symbol
    us = symbol.market.upper() in ('NASDAQ', 'NYSE', 'AMEX')
    return '\n'.join([
        '<b>📈 EMA30 우상향 · 일봉</b>',
        f'<a href="{html.escape(stock_url(symbol), quote=True)}">{html.escape(symbol.name)} ({html.escape(symbol.code)})</a>',
        f'• {"미국" if us else "국내"} · {result.signal_time:%Y-%m-%d} 확정 일봉',
        f'• {_ema30_line_label(result, us=us)}',
        '※ 차트 확인용 · 자동매매·손익 보장 없음',
    ])


def render_major_daily(result: Evaluation) -> str:
    symbol = result.symbol
    us = symbol.market.upper() in ('NASDAQ', 'NYSE', 'AMEX')
    if result.stage == 'DAILY_RSI2_PULLBACK':
        title = '📉 RSI(2) 눌림목 · 일봉'
        detail = _rsi2_line_label(result, us=us)
        exit_rule = '• 매도 기준: 일봉 종가 SMA5 위 회복 (또는 최대 10거래일)'
    else:
        title = '🐢 터틀 20일 돌파 · 일봉'
        detail = _turtle_line_label(result, us=us)
        exit_rule = '• 매도 기준: 일봉 종가 직전 10거래일 저점 이탈 시'
    return '\n'.join([
        f'<b>{title}</b>',
        f'<a href="{html.escape(stock_url(symbol), quote=True)}">{html.escape(symbol.name)} ({html.escape(symbol.code)})</a>',
        f'• {"미국" if us else "국내"} · {result.signal_time:%Y-%m-%d} 확정 일봉',
        f'• {detail}',
        exit_rule,
        '※ 차트 확인용 · 자동매매·손익 보장 없음',
    ])


def render_monthly_sma10(result: Evaluation) -> str:
    symbol = result.symbol
    us = symbol.market.upper() in ('NASDAQ', 'NYSE', 'AMEX')
    is_up = result.stage == 'MONTHLY_SMA10_UP'
    title = '🟢 월마감 추천 (상승 초입)' if is_up else '🔴 월마감 경고 (하락 전환)'
    basis = result.evidence.get('basis_month', f'{result.signal_time:%Y-%m}')
    note = ('• 매도 기준: 확정 월봉 종가 SMA10 -3% 이탈 시'
            if is_up else '• 대세 하락 전환 경고 (확정 월봉 SMA10 -3% 이탈)')
    return '\n'.join([
        f'<b>{title}</b>',
        f'<a href="{html.escape(stock_url(symbol), quote=True)}">{html.escape(symbol.name)} ({html.escape(symbol.code)})</a>',
        f'• {"미국" if us else "국내"} · {basis} 확정 월봉',
        f'• {_monthly_sma10_line_label(result, us=us)}',
        note,
        '※ 차트 확인용 · 자동매매·손익 보장 없음',
    ])


def render_telegram(result: Evaluation) -> str:
    if result.stage in {'MONTHLY_SMA10_UP', 'MONTHLY_SMA10_DOWN'}:
        return render_monthly_sma10(result)
    if result.stage in {'DAILY_RSI2_PULLBACK', 'DAILY_TURTLE_BREAKOUT'}:
        return render_major_daily(result)
    if result.stage == 'DAILY_EMA30_RISE':
        return render_ema30_rise(result)
    if result.stage in {'DAILY_RECOVERY', 'DAILY_200_BOUNCE'}:
        return render_daily_recovery(result)
    symbol = result.symbol
    is_us = symbol.market.upper() in ("NASDAQ", "NYSE", "AMEX")
    curr_prefix = "$" if is_us else ""
    price_digits = 2 if is_us else 0
    market_badge = "🇺🇸 미국주식" if is_us else "🇰🇷 국내주식"

    horizon_badge = ""
    if result.stage == "DAILY_MEDIUM_SWING":
        horizon_badge = "🌊 중기 스윙 트랙"
        pattern_label = str(result.evidence.get("pattern_label", "수급건조·쌍바닥 턴업"))
        title, icon = pattern_label, "🌊"
    elif result.stage in {"DAILY_WATCH", "DAILY_COMPRESSION_WATCH", "DAILY_SPRING"}:
        horizon_badge = "⚡ 단기 스윙"
        if result.stage == "DAILY_WATCH":
            title, icon = "일봉 주도봉 눌림", "⚡"
        elif result.stage == "DAILY_SPRING":
            title, icon = "와이코프 스프링 반전", "🌪️"
        else:
            reset_line = result.evidence.get("reset_reference_line", "EMA50")
            title, icon = f"일봉 {reset_line} 재점화", "⚡"
    elif result.stage in {"WEEKLY_WATCH", "WEEKLY_COMPRESSION"}:
        horizon_badge = "🌊 중기 주봉 추세"
        if result.stage == "WEEKLY_WATCH":
            title, icon = "주봉 첫 눌림목", "🌊"
        else:
            title, icon = "주봉 베이스 수축 돌파", "🌊"
    elif result.stage in {"MONTHLY_WATCH", "MONTHLY_COMPRESSION"}:
        horizon_badge = "🏛️ 장기 월봉 슈퍼사이클"
        if result.stage == "MONTHLY_WATCH":
            title, icon = "월봉 대세 첫 눌림목", "🏛️"
        else:
            title, icon = "월봉 장기 박스 돌파", "🏛️"
    elif result.stage == "CANDIDATE":
        title, icon = "후보 감시", "👀"
    else:
        title, icon = "진입 확인", "✅"

    clean_code = symbol.code.rsplit(".", 1)[0] if is_us else symbol.code
    if result.stage in {"DAILY_MEDIUM_SWING", "DAILY_WATCH", "DAILY_COMPRESSION_WATCH", "DAILY_SPRING"}:
        signal_label = f"{result.signal_time:%Y-%m-%d} (현지 거래일)"
    elif result.stage in {"WEEKLY_WATCH", "WEEKLY_COMPRESSION"}:
        signal_label = f"{result.signal_time:%Y-%m-%d} (주봉 기준)"
    elif result.stage in {"MONTHLY_WATCH", "MONTHLY_COMPRESSION"}:
        signal_label = f"{result.signal_time:%Y-%m} (월봉 기준)"
    else:
        signal_label = f"{result.signal_time.astimezone(KST):%Y-%m-%d %H:%M} (KST)"
    regime = result.evidence.get("market_regime")
    regime_badge = f" · 장세: <code>{regime} {'🟢' if regime == 'BULL' else '🟡' if regime == 'CHOP' else '🔴'}</code>" if regime else ""
    header_category = f"{horizon_badge} · " if horizon_badge else ""

    sector = result.evidence.get("sector")
    is_leading = bool(sector) and result.evidence.get("is_leading_sector", False)
    sector_badge = f" · 업종: <code>{html.escape(sector)}</code>{' 🔥' if is_leading else ''}" if sector else ""

    evidence = result.evidence
    lines = [
        f"{icon} <b>[{market_badge} · {header_category}{html.escape(result.strategy)} · {html.escape(title)}]</b>",
    ]
    if is_leading:
        lines.append(f"🔥 <b>[주도 섹터 프리미엄: {html.escape(sector)}]</b>")
    if evidence.get("is_175m_aligned"):
        lines.append("⚡ <b>[175분봉 슈퍼 정배열] EMA9 > SMA20 > EMA50 > SMA200 확정</b>")
    lines.extend([
        f'<a href="{html.escape(stock_url(symbol), quote=True)}"><b>{html.escape(symbol.name)} ({html.escape(clean_code)})</b></a>',
        f"• 시장: <code>{html.escape(symbol.market)}</code> · 등급: <code>{html.escape(result.grade or '-')}</code>{sector_badge}{regime_badge}",
        f"• 기준: <code>{signal_label}</code>",
    ])
    if result.stage == "DAILY_MEDIUM_SWING":
        if evidence.get("sma200") is not None:
            ma_stack_str = (
                f"SMA20 {_number(evidence.get('sma20'), price_digits, curr_prefix)} &gt; "
                f"EMA50 {_number(evidence.get('ema50'), price_digits, curr_prefix)} &gt; "
                f"SMA200 {_number(evidence.get('sma200'), price_digits, curr_prefix)}"
            )
        elif evidence.get("sma100") is not None:
            ma_stack_str = (
                f"SMA20 {_number(evidence.get('sma20'), price_digits, curr_prefix)} &gt; "
                f"EMA50 {_number(evidence.get('ema50'), price_digits, curr_prefix)} &gt; "
                f"SMA100 {_number(evidence.get('sma100'), price_digits, curr_prefix)}"
            )
        else:
            ma_stack_str = (
                f"EMA9 {_number(evidence.get('ema9'), price_digits, curr_prefix)} &gt; "
                f"SMA20 {_number(evidence.get('sma20'), price_digits, curr_prefix)} &gt; "
                f"EMA50 {_number(evidence.get('ema50'), price_digits, curr_prefix)}"
            )
        lines.extend([
            f"• 확정 일봉: <code>{html.escape(str(evidence.get('daily_basis_date', '-')))}</code> · 종가: <code>{_number(evidence.get('daily_close'), price_digits, curr_prefix)}</code> (<code>+{_number(evidence.get('signal_change_pct'))}%</code>)",
            f"• 이평선 정배열: <code>{ma_stack_str}</code>",
        ])
        if evidence.get("pivot_price"):
            lines.append(
                f"• VCP 박스돌파: <code>{int(evidence.get('base_bars', 0))}일 수축(진폭 {_number(evidence.get('base_range_pct'), 1)}%)</code> → 피벗 <code>{_number(evidence.get('pivot_price'), price_digits, curr_prefix)}</code> 돌파 (<code>{_number(evidence.get('breakout_vol_ratio'), 2)}x</code>)"
            )
        if evidence.get("ignition_date"):
            lines.append(
                f"• 수급건조 눌림: <code>기준봉({html.escape(str(evidence.get('ignition_date')))}, +{_number(evidence.get('ignition_change_pct'))}%, {_number(evidence.get('ignition_value_ratio'))}x)</code> → <code>{int(evidence.get('pullback_bars', 0))}일</code> 수축(<code>{_number(float(evidence.get('vol_dry_ratio', 0)) * 100, 1)}%</code>)"
            )
        if evidence.get("w_support_line"):
            lines.append(
                f"• 짝궁뎅이 쌍바닥: <code>{html.escape(str(evidence.get('w_support_line')))}</code> 지지 · 우측저점 <code>+{_number(evidence.get('higher_low_pct'))}%</code> · 거래량 <code>{_number(float(evidence.get('right_left_vol_ratio', 0)) * 100, 0)}%</code> 수축"
            )
        if evidence.get("turnup_vol_expansion") is not None:
            lines.append(
                f"• 라이언 검증: <code>반전거래량 {_number(evidence.get('turnup_vol_expansion'), 2)}x 증가 · 눌림 세력분배봉 0건</code>"
            )
        lines.extend([
            f"• 🎯 1차 반익절(50%): <code>{_number(evidence.get('tp1_price'), price_digits, curr_prefix)} (+{_number(evidence.get('tp1_pct', 4.0), 1)}%)</code>",
            f"• 🛡️ 본절래칫(BEP): <code>{_number(evidence.get('bep_price'), price_digits, curr_prefix)} (+{_number(evidence.get('bep_offset_pct', 0.5), 1)}%)</code> 손실 0% 잠금",
            f"• 🚀 2차 추세러너(50%): <code>일봉20MA({_number(evidence.get('runner_sma20', evidence.get('sma20')), price_digits, curr_prefix)})·주봉9EMA</code> 추세 홀딩",
            "※ 당일 종가마감 기준 추천이며 자동 주문은 실행하지 않습니다.",
        ])
    elif result.stage == "DAILY_WATCH":
        lines.extend([
            f"• 확정 일봉: <code>{html.escape(str(evidence.get('daily_basis_date', '-')))}</code> · 종가: <code>{_number(evidence.get('daily_close'), price_digits, curr_prefix)}</code>",
            f"• EMA9/SMA20/EMA50: <code>{_number(evidence.get('ema9'), price_digits, curr_prefix)} / {_number(evidence.get('sma20'), price_digits, curr_prefix)} / {_number(evidence.get('ema50'), price_digits, curr_prefix)}</code>",
            f"• 주도봉: <code>{html.escape(str(evidence.get('impulse_date', '-')))}</code> · 거래대금 <code>{_number(evidence.get('impulse_value_ratio'))}x</code> · 상승폭 <code>{_number(evidence.get('impulse_pct'))}%</code>",
            f"• 눌림: <code>{int(evidence.get('pullback_bars', 0))}거래일</code> · 저가 <code>{_number(evidence.get('pullback_low'), price_digits, curr_prefix)}</code> · 거래대금 수축 <code>{_number(evidence.get('contraction_ratio'))}x</code>",
            f"• 반전봉 거래대금: <code>{_number(evidence.get('signal_value_ratio'))}x</code> · 구조 손절거리 <code>{_number(evidence.get('stop_distance_pct'))}%</code>",
            "• 의미: <code>대량 거래 주도봉 이후 EMA9~SMA20 첫 눌림과 일봉 양봉 회복</code>",
            "※ 완성된 전일 일봉 기반 추천이며 자동 주문은 실행하지 않습니다.",
        ])
    elif result.stage == "DAILY_COMPRESSION_WATCH":
        reset_line = html.escape(str(evidence.get("reset_reference_line", "EMA50")))
        reset_reference = evidence.get("reset_reference", evidence.get("reset_ema50"))
        opening_status = {
            "UNVERIFIED": "당일 시가 미확인 · 현재가 추격 여부 직접 확인",
            "WITHIN_LIMIT_AT_OPEN": "시가는 추격 상한 이내 · 현재가 재확인 필요",
            "ABOVE_CHASE_LIMIT": "시가가 추격 상한 초과 · 추격 금지",
            "BELOW_INVALIDATION": "시가가 구조 무효화선 이하 · 후보 무효",
        }.get(evidence.get("opening_gap_status"), "당일 가격 미검증")
        lines.extend([
            f"• 확정 일봉: <code>{html.escape(str(evidence.get('daily_basis_date', '-')))}</code> · 종가 <code>{_number(evidence.get('daily_close'), price_digits, curr_prefix)}</code>",
            f"• {reset_line} 재시험: <code>{html.escape(str(evidence.get('reset_date', '-')))}</code> · 저가 <code>{_number(evidence.get('reset_low'), price_digits, curr_prefix)}</code> / {reset_line} <code>{_number(reset_reference, price_digits, curr_prefix)}</code>",
            f"• 압축: <code>{int(evidence.get('compression_bars', 0))}거래일</code> · 최근 고가 <code>{_number(evidence.get('compression_high'), price_digits, curr_prefix)}</code> · 거래대금 수축 <code>{_number(evidence.get('contraction_ratio'))}배</code>",
            f"• 재점화 거래대금: <code>{_number(evidence.get('signal_value_ratio'))}배</code> · 구조 무효화 거리 <code>{_number(evidence.get('stop_distance_pct'))}%</code>",
            f"• 다음 날 시가: <code>{_number(evidence.get('opening_price'), price_digits, curr_prefix)}</code> · {html.escape(opening_status)}",
            "• 확정된 전일 일봉의 추천 후보이며, 당일 실시간 진입 신호나 자동 주문이 아닙니다.",
        ])
    elif result.stage == "DAILY_SPRING":
        support_line = html.escape(str(evidence.get("support_line", "SMA20")))
        lines.extend([
            f"• 확정 일봉: <code>{html.escape(str(evidence.get('daily_basis_date', '-')))}</code> · 종가 <code>{_number(evidence.get('daily_close'), price_digits, curr_prefix)}</code>",
            f"• 스프링 저점: <code>{_number(evidence.get('spring_low'), price_digits, curr_prefix)}</code> (지지선 이탈 개미털기 확인)",
            f"• 재탈환 지지선: <code>{support_line} ({_number(evidence.get('support_price'), price_digits, curr_prefix)})</code>",
            f"• 재탈환 거래대금: <code>{_number(evidence.get('signal_value_ratio'))}배 폭발</code> · 구조 손절거리 <code>{_number(evidence.get('stop_distance_pct'))}%</code>",
            "• 의미: <code>지지선 페이크 이탈 후 대량 거래 수반 지지선 강력 재탈환</code>",
            "※ 완성된 전일 일봉 기반 추천이며 자동 주문은 실행하지 않습니다.",
        ])
    elif result.stage == "WEEKLY_WATCH":
        lines.extend([
            f"• 확정 주봉: <code>{html.escape(str(evidence.get('weekly_basis_date', '-')))}</code> · 종가 <code>{_number(evidence.get('weekly_close'), price_digits, curr_prefix)}</code>",
            f"• 9주/20주/50주선: <code>{_number(evidence.get('ema9w'), price_digits, curr_prefix)} / {_number(evidence.get('sma20w'), price_digits, curr_prefix)} / {_number(evidence.get('ema50w'), price_digits, curr_prefix)}</code>",
            f"• 주도 주봉: <code>{html.escape(str(evidence.get('impulse_date', '-')))}</code> · 거래량 <code>{_number(evidence.get('impulse_vol_ratio'))}x</code> · 주간상승폭 <code>+{_number(evidence.get('impulse_gain_pct'))}%</code>",
            f"• 눌림 주수: <code>{evidence.get('pullback_weeks')}주</code> · 저가 <code>{_number(evidence.get('pullback_low'), price_digits, curr_prefix)}</code> · 거래량 고갈 <code>{_number(evidence.get('volume_dry_ratio'))}배</code>",
            f"• 목표 기간: <code>{evidence.get('holding_target', '1개월 ~ 6개월')}</code>",
            f"• 익절 원칙: <code>{evidence.get('trailing_rule', '주봉 9주선 이탈 시 트레일링')}</code>",
        ])
    elif result.stage == "WEEKLY_COMPRESSION":
        lines.extend([
            f"• 확정 주봉: <code>{html.escape(str(evidence.get('weekly_basis_date', '-')))}</code> · 종가 <code>{_number(evidence.get('weekly_close'), price_digits, curr_prefix)}</code>",
            f"• 9주/20주/50주선: <code>{_number(evidence.get('ema9w'), price_digits, curr_prefix)} / {_number(evidence.get('sma20w'), price_digits, curr_prefix)} / {_number(evidence.get('ema50w'), price_digits, curr_prefix)}</code>",
            f"• 수축 베이스: <code>{evidence.get('base_weeks')}주간 변동폭 {_number(evidence.get('base_range_pct'))}%</code> (저가: {_number(evidence.get('base_low'), price_digits, curr_prefix)})",
            f"• 재점화 거래량: <code>{_number(evidence.get('ignition_vol_ratio'))}배 돌파</code>",
            f"• 목표 기간: <code>{evidence.get('holding_target', '1개월 ~ 6개월')}</code>",
            f"• 익절 원칙: <code>{evidence.get('trailing_rule', '주봉 9주선 이탈 시 트레일링')}</code>",
        ])
    elif result.stage == "MONTHLY_WATCH":
        lines.extend([
            f"• 확정 월봉: <code>{html.escape(str(evidence.get('monthly_basis_date', '-')))}</code> · 종가 <code>{_number(evidence.get('monthly_close'), price_digits, curr_prefix)}</code>",
            f"• 9개월/20개월선: <code>{_number(evidence.get('ema9m'), price_digits, curr_prefix)} / {_number(evidence.get('sma20m'), price_digits, curr_prefix)}</code>",
            f"• 대세 주도봉: <code>{html.escape(str(evidence.get('impulse_date', '-')))}</code> · 거래량 <code>{_number(evidence.get('impulse_vol_ratio'))}x</code> · 월간상승폭 <code>+{_number(evidence.get('impulse_gain_pct'))}%</code>",
            f"• 눌림 개월: <code>{evidence.get('pullback_months')}개월</code> · 저가 <code>{_number(evidence.get('pullback_low'), price_digits, curr_prefix)}</code> · 거래량 고갈 <code>{_number(evidence.get('volume_dry_ratio'))}배</code>",
            f"• 목표 기간: <code>{evidence.get('holding_target', '6개월 ~ 2년 (텐배거 파동)')}</code>",
            f"• 익절 원칙: <code>{evidence.get('trailing_rule', '월봉 9월선 이탈 시 최종 졸업')}</code>",
        ])
    elif result.stage == "MONTHLY_COMPRESSION":
        lines.extend([
            f"• 확정 월봉: <code>{html.escape(str(evidence.get('monthly_basis_date', '-')))}</code> · 종가 <code>{_number(evidence.get('monthly_close'), price_digits, curr_prefix)}</code>",
            f"• 9개월/20개월선: <code>{_number(evidence.get('ema9m'), price_digits, curr_prefix)} / {_number(evidence.get('sma20m'), price_digits, curr_prefix)}</code>",
            f"• 장기 박스 수축: <code>{evidence.get('base_months')}개월간 변동폭 {_number(evidence.get('base_range_pct'))}%</code>",
            f"• 재점화 거래량: <code>{_number(evidence.get('ignition_vol_ratio'))}배 돌파</code>",
            f"• 목표 기간: <code>{evidence.get('holding_target', '6개월 ~ 2년 (텐배거 파동)')}</code>",
            f"• 익절 원칙: <code>{evidence.get('trailing_rule', '월봉 9월선 이탈 시 최종 졸업')}</code>",
        ])
    elif result.strategy.startswith("#2"):
        lines.extend([
            f"• 구조: <code>{html.escape(str(evidence.get('pullback_type', '-')))}</code> · 눌림 저가: <code>{_number(evidence.get('pullback_low'), price_digits, curr_prefix)}</code>",
            f"• 최근접 이평선: <code>{html.escape(str(evidence.get('nearest_ma', '-')))}</code> · EMA9: <code>{_number(evidence.get('ema9'), price_digits, curr_prefix)}</code>",
            f"• 수축/반등 거래대금: <code>{_number(evidence.get('contraction_ratio'))}x / {_number(evidence.get('bounce_value_ratio'))}x</code>",
        ])
    else:
        lines.extend([
            f"• W: L1 <code>{_number(evidence.get('l1'), price_digits, curr_prefix)}</code> → 넥라인 <code>{_number(evidence.get('neckline'), price_digits, curr_prefix)}</code> → L2 <code>{_number(evidence.get('l2'), price_digits, curr_prefix)}</code>",
            f"• 반전 거래대금: <code>{_number(evidence.get('volume_ratio'))}x</code> · Sweep/Reclaim: <code>{evidence.get('sweep_reclaim', False)}</code>",
        ])
    lines.extend([
        f"• 트리거: <code>{_number(result.trigger, price_digits, curr_prefix)}</code> · 추격 상한: <code>{_number(result.chase_limit, price_digits, curr_prefix)}</code>",
        f"• 무효화: <code>{_number(result.invalidation, price_digits, curr_prefix)}</code> · 저항/RR: <code>{_number(result.nearest_resistance, price_digits, curr_prefix)} / {_number(result.rr)}</code>",
        f"• 데이터: <code>{html.escape(str(evidence.get('value_quality', 'unknown')))}</code>",
    ])
    if evidence.get("resistance_status") == "OPEN_AIR":
        lines.append("※ 확인된 상단 저항이 없어 예상 손익비를 산정할 수 없습니다.")
    return "\n".join(lines)
