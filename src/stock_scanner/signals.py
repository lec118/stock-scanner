from __future__ import annotations

import html
from datetime import timedelta, timezone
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
    return f"https://finance.naver.com/item/main.naver?code={quote(clean, safe='')}"


def _number(value: object, digits: int = 2, prefix: str = "") -> str:
    if value is None:
        return "-"
    try:
        formatted = f"{float(value):,.{digits}f}"
        return f"{prefix}{formatted}" if prefix else formatted
    except (TypeError, ValueError):
        return html.escape(str(value))


def render_summary(market: str, total_universe: int, valid_data: int, evaluations: int) -> str:
    flag = "🇺🇸" if market.upper() in ("US", "NASDAQ", "NYSE") else "🇰🇷"
    market_name = "미국주식(US)" if market.upper() in ("US", "NASDAQ", "NYSE") else "국내주식(KRX)"
    if evaluations > 0:
        status_text = f"🎯 <b>추천 종목 {evaluations}건 포착</b>"
    else:
        status_text = "💤 <b>조건 부합 종목 0건 (시장 관망)</b>"
    return (
        f"{flag} <b>[{market_name} 스캔 브리핑]</b>\n"
        f"• 유니버스: <code>{valid_data}/{total_universe}개 종목 점검</code>\n"
        f"• 상태: {status_text}\n"
        f"• 안내: <code>엄격한 프라이스 액션 기준 미달 시 불필요한 알림은 발송하지 않습니다.</code>"
    )


def render_telegram(result: Evaluation) -> str:
    symbol = result.symbol
    is_us = symbol.market.upper() in ("NASDAQ", "NYSE", "AMEX")
    curr_prefix = "$" if is_us else ""
    price_digits = 2 if is_us else 0
    market_badge = "🇺🇸 미국주식" if is_us else "🇰🇷 국내주식"

    if result.stage == "DAILY_WATCH":
        title, icon = "일봉 주도봉 눌림", "📅"
    elif result.stage == "DAILY_COMPRESSION_WATCH":
        reset_line = result.evidence.get("reset_reference_line", "EMA50")
        title, icon = f"일봉 {reset_line} 재점화", "📈"
    elif result.stage == "CANDIDATE":
        title, icon = "후보 감시", "👀"
    else:
        title, icon = "진입 확인", "✅"

    clean_code = symbol.code.rsplit(".", 1)[0] if is_us else symbol.code
    if result.stage in {"DAILY_WATCH", "DAILY_COMPRESSION_WATCH"}:
        signal_label = f"{result.signal_time:%Y-%m-%d} (현지 거래일)"
    else:
        signal_label = f"{result.signal_time.astimezone(KST):%Y-%m-%d %H:%M} (KST)"
    regime = result.evidence.get("market_regime")
    regime_badge = f" · 장세: <code>{regime} {'🟢' if regime == 'BULL' else '🟡' if regime == 'CHOP' else '🔴'}</code>" if regime else ""
    lines = [
        f"{icon} <b>[{market_badge} · {html.escape(result.strategy)} · {title}]</b>",
        f'<a href="{html.escape(stock_url(symbol), quote=True)}"><b>{html.escape(symbol.name)} ({html.escape(clean_code)})</b></a>',
        f"• 시장: <code>{html.escape(symbol.market)}</code> · 등급: <code>{html.escape(result.grade or '-')}</code>{regime_badge}",
        f"• 기준: <code>{signal_label}</code>",
    ]
    evidence = result.evidence
    if result.stage == "DAILY_WATCH":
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
