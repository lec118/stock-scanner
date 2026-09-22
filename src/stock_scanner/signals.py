from __future__ import annotations

import html

from stock_scanner.models import Evaluation


def naver_url(code: str) -> str:
    return f"https://finance.naver.com/item/main.naver?code={code}"


def _number(value: object, digits: int = 2) -> str:
    if value is None:
        return "-"
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return html.escape(str(value))


def render_telegram(result: Evaluation) -> str:
    if result.stage == "DAILY_WATCH":
        title, icon = "일봉 주도봉 눌림 후보", "📅"
    elif result.stage == "DAILY_COMPRESSION_WATCH":
        title, icon = "일봉 EMA50 재점화 후보", "📈"
    elif result.stage == "CANDIDATE":
        title, icon = "후보 감시", "👀"
    else:
        title, icon = "진입 확인", "✅"
    symbol = result.symbol
    lines = [
        f"{icon} <b>[{html.escape(result.strategy)} · {title}]</b>",
        f'<a href="{naver_url(symbol.code)}"><b>{html.escape(symbol.name)} ({symbol.code})</b></a>',
        f"• 시장: <code>{html.escape(symbol.market)}</code> · 등급: <code>{html.escape(result.grade or '-')}</code>",
        f"• 시각: <code>{result.signal_time:%Y-%m-%d %H:%M KST}</code>",
    ]
    evidence = result.evidence
    if result.stage == "DAILY_WATCH":
        lines.extend([
            f"• 확정 일봉: <code>{html.escape(str(evidence.get('daily_basis_date', '-')))}</code> · 종가: <code>{_number(evidence.get('daily_close'), 0)}</code>",
            f"• EMA9/SMA20/EMA50: <code>{_number(evidence.get('ema9'), 0)} / {_number(evidence.get('sma20'), 0)} / {_number(evidence.get('ema50'), 0)}</code>",
            f"• 주도봉: <code>{html.escape(str(evidence.get('impulse_date', '-')))}</code> · 거래대금 <code>{_number(evidence.get('impulse_value_ratio'))}x</code> · 상승폭 <code>{_number(evidence.get('impulse_pct'))}%</code>",
            f"• 눌림: <code>{int(evidence.get('pullback_bars', 0))}거래일</code> · 저가 <code>{_number(evidence.get('pullback_low'), 0)}</code> · 거래대금 수축 <code>{_number(evidence.get('contraction_ratio'))}x</code>",
            f"• 반전봉 거래대금: <code>{_number(evidence.get('signal_value_ratio'))}x</code> · 구조 손절거리 <code>{_number(evidence.get('stop_distance_pct'))}%</code>",
            "• 의미: <code>대량 거래 주도봉 이후 EMA9~SMA20 첫 눌림과 일봉 양봉 회복</code>",
            "※ 완성된 전일 일봉 기반 추천이며 자동 주문은 실행하지 않습니다.",
        ])
    elif result.stage == "DAILY_COMPRESSION_WATCH":
        opening_status = {
            "UNVERIFIED": "당일 시가 미확인 · 현재가 추격 여부 직접 확인",
            "WITHIN_LIMIT_AT_OPEN": "시가는 추격 상한 이내 · 현재가 재확인 필요",
            "ABOVE_CHASE_LIMIT": "시가가 추격 상한 초과 · 추격 금지",
            "BELOW_INVALIDATION": "시가가 구조 무효화선 이하 · 후보 무효",
        }.get(evidence.get("opening_gap_status"), "당일 가격 미검증")
        lines.extend([
            f"• 확정 일봉: <code>{html.escape(str(evidence.get('daily_basis_date', '-')))}</code> · 종가 <code>{_number(evidence.get('daily_close'), 0)}</code>",
            f"• EMA50 재시험: <code>{html.escape(str(evidence.get('reset_date', '-')))}</code> · 저가 <code>{_number(evidence.get('reset_low'), 0)}</code> / EMA50 <code>{_number(evidence.get('reset_ema50'), 0)}</code>",
            f"• 압축: <code>{int(evidence.get('compression_bars', 0))}거래일</code> · 최근 고가 <code>{_number(evidence.get('compression_high'), 0)}</code> · 거래대금 수축 <code>{_number(evidence.get('contraction_ratio'))}배</code>",
            f"• 재점화 거래대금: <code>{_number(evidence.get('signal_value_ratio'))}배</code> · 구조 무효화 거리 <code>{_number(evidence.get('stop_distance_pct'))}%</code>",
            f"• 다음 날 시가: <code>{_number(evidence.get('opening_price'), 0)}</code> · {html.escape(opening_status)}",
            "• 확정된 전일 일봉의 추천 후보이며, 당일 실시간 진입 신호나 자동 주문이 아닙니다.",
        ])
    elif result.strategy.startswith("#2"):
        lines.extend([
            f"• 구조: <code>{html.escape(str(evidence.get('pullback_type', '-')))}</code> · 눌림 저가: <code>{_number(evidence.get('pullback_low'))}</code>",
            f"• 최근접 이평선: <code>{html.escape(str(evidence.get('nearest_ma', '-')))}</code> · EMA9: <code>{_number(evidence.get('ema9'))}</code>",
            f"• 수축/반등 거래대금: <code>{_number(evidence.get('contraction_ratio'))}x / {_number(evidence.get('bounce_value_ratio'))}x</code>",
        ])
    else:
        lines.extend([
            f"• W: L1 <code>{_number(evidence.get('l1'))}</code> → 넥라인 <code>{_number(evidence.get('neckline'))}</code> → L2 <code>{_number(evidence.get('l2'))}</code>",
            f"• 반전 거래대금: <code>{_number(evidence.get('volume_ratio'))}x</code> · Sweep/Reclaim: <code>{evidence.get('sweep_reclaim', False)}</code>",
        ])
    lines.extend([
        f"• 트리거: <code>{_number(result.trigger, 0)}</code> · 추격 상한: <code>{_number(result.chase_limit, 0)}</code>",
        f"• 무효화: <code>{_number(result.invalidation, 0)}</code> · 저항/RR: <code>{_number(result.nearest_resistance, 0)} / {_number(result.rr)}</code>",
        f"• 데이터: <code>{html.escape(str(evidence.get('value_quality', 'unknown')))}</code>",
    ])
    return "\n".join(lines)
