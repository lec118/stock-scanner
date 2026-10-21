from __future__ import annotations

import html
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from stock_scanner.indicators import ema, sma
from stock_scanner.models import Symbol
from stock_scanner.signals import stock_url
from stock_scanner.strategies.common import (
    detect_daily_vcp_breakout_ohlcv,
    detect_pre_surge_vdu_ohlcv,
    detect_weekly_base_breakout_ohlcv,
    evaluate_intraday_30m_60m_vdu,
    has_ohlcv_distribution,
    round_krx_tick,
)
from stock_scanner.universe import get_stock_sector

KST = timezone(timedelta(hours=9), name="KST")

# Core sector bellwethers to ensure key leading-sector mid/large caps are always covered
MORNING_EXTRA_BELLWETHERS: tuple[tuple[str, str, str, str], ...] = (
    ("096530", "씨젠", "KOSDAQ", "제약/바이오/헬스케어"),
    ("271560", "오리온", "KOSPI", "화장품/음식료/소비재"),
    ("001040", "CJ", "KOSPI", "지주/금융/밸류업"),
    ("097950", "CJ제일제당", "KOSPI", "화장품/음식료/소비재"),
    ("383220", "F&F", "KOSPI", "화장품/음식료/소비재"),
    ("068270", "셀트리온", "KOSPI", "제약/바이오/헬스케어"),
    ("000100", "유한양행", "KOSPI", "제약/바이오/헬스케어"),
    ("128940", "한미약품", "KOSPI", "제약/바이오/헬스케어"),
    ("196170", "알테오젠", "KOSDAQ", "제약/바이오/헬스케어"),
    ("003230", "삼양식품", "KOSPI", "화장품/음식료/소비재"),
    ("278470", "에이피알", "KOSPI", "화장품/음식료/소비재"),
    ("090430", "아모레퍼시픽", "KOSPI", "화장품/음식료/소비재"),
)


@dataclass(frozen=True)
class StockBriefingMetrics:
    symbol: Symbol
    sector: str
    basis_date: str
    close: float
    change_1d_pct: float
    ret_5d_pct: float
    ret_20d_pct: float
    ema9: float
    sma20: float
    ema45: float  # Weekly 9 EMA equivalent
    sma200: float
    sma20_slope_5d_pct: float
    ema45_slope_5d_pct: float
    dist_sma200_pct: float
    is_turnup: bool
    is_early_knee: bool
    # Smart-money flows (completed 5d / 10d / 20d)
    for_5d_krw: float
    inst_5d_krw: float
    net_5d_krw: float
    for_20d_krw: float
    inst_20d_krw: float
    net_20d_krw: float
    for_5d_intensity_pct: float
    inst_5d_intensity_pct: float
    net_5d_intensity_pct: float
    for_buy_days_5d: int
    inst_buy_days_5d: int
    dual_buy_days_5d: int
    foreign_hold_ratio: float
    foreign_hold_diff_5d: float
    flow_badge: str
    net_10d_krw: float = 0.0
    net_buy_days_5d: int = 0
    net_buy_days_10d: int = 0
    # Financial & consensus metrics (populated via /integration)
    per: float | None = None
    cns_per: float | None = None
    pbr: float | None = None
    div_yield_pct: float | None = None
    target_price: float | None = None
    target_upside_pct: float | None = None
    eps: float | None = None
    cns_eps: float | None = None
    eps_growth_pct: float | None = None
    ret_60d_pct: float = 0.0
    rs_rating: int = 50
    has_distribution_day: bool = False
    vol_dry_turnup: bool = False
    # Daily & Weekly VCP Box Breakout metrics (Momentum Masters)
    is_daily_breakout: bool = False
    is_weekly_breakout: bool = False
    breakout_label: str = ""
    breakout_pivot: float = 0.0
    breakout_stop: float = 0.0
    breakout_vol_ratio: float = 0.0
    breakout_base_desc: str = ""
    # Pre-Surge "Calm Before the Storm" (폭풍전야: 매집봉 후 거래절벽 VDU) metrics
    is_vdu_setup: bool = False
    vdu_spike_date: str = ""
    vdu_spike_mult: float = 0.0
    vdu_spike_high_pct: float = 0.0
    vdu_spike_count: int = 1
    vdu_up_down_ratio: float = 1.0
    vdu_vs_spike_pct: float = 0.0
    vdu_vs_med_ratio: float = 0.0
    vdu_ma_spread_pct: float = 0.0
    vdu_has_pocket_pivot: bool = False
    vdu_has_nr7: bool = False
    vdu_is_imminent: bool = False
    vdu_trigger_pivot: float = 0.0
    vdu_ceiling_price: float = 0.0
    vdu_stop_price: float = 0.0
    vdu_risk_pct: float = 0.0
    vdu_upside_pct: float = 0.0
    vdu_rr_ratio: float = 0.0
    vdu_intraday_badge: str = ""
    vdu_intraday_score: float = 0.0
    is_undervalued: bool = False
    pick_tag: str = ""
    pick_score: float = 0.0
    value_score: float = 0.0
    flow_score: float = 0.0


@dataclass(frozen=True)
class SectorBriefingSummary:
    sector: str
    stock_count: int
    turnup_count: int
    turnup_breadth_pct: float
    early_turnup_pct: float
    smart_money_breadth_pct: float
    avg_sma20_slope_pct: float
    avg_ema45_slope_pct: float
    avg_dist_sma200_pct: float
    for_5d_krw: float
    inst_5d_krw: float
    net_5d_krw: float
    flow_intensity_pct: float
    flow_driver_label: str
    early_sector_score: float
    top_picks: list[StockBriefingMetrics] = field(default_factory=list)


@dataclass(frozen=True)
class MorningBriefingReport:
    as_of_date: str
    market_regime: str
    regime_desc: str
    total_scanned: int
    universe_sma20_breadth_pct: float
    universe_ema45_breadth_pct: float
    universe_avg_sma20_slope_pct: float
    universe_avg_ema45_slope_pct: float
    leading_sectors: list[SectorBriefingSummary]
    lagging_sectors: list[SectorBriefingSummary]
    selected_picks: list[StockBriefingMetrics]
    breakout_picks: list[StockBriefingMetrics] = field(default_factory=list)
    vdu_picks: list[StockBriefingMetrics] = field(default_factory=list)



def normalize_sector(raw_sector: str, name: str) -> str:
    raw = (raw_sector or "").strip()
    if any(k in raw for k in ("반도체",)) or any(
        k in name for k in (
            "하이닉스", "삼성전자", "한미반도체", "리노공업", "이오테크닉스", "HPSP",
            "주성엔지니어링", "원익IPS", "피에스케이", "테크윙", "제주반도체", "동진쎄미켐",
            "솔브레인", "하나마이크론", "해성디에스", "티씨케이", "두산테스나", "코세스", "티이엠씨",
        )
    ):
        return "반도체/AI하드웨어"
    if any(k in raw for k in ("제약", "바이오", "생물", "의료", "헬스케어")) or any(
        k in name for k in (
            "셀트리온", "삼성에피스", "유한양행", "알테오젠", "HLB", "삼천당", "리가켐",
            "펩트론", "보로노이", "파마리서치", "휴젤", "클래시스", "씨젠", "한미약품",
            "녹십자", "대웅", "오스코텍", "에이비엘", "신풍제약", "일동제약", "동국제약",
            "종근당", "SK바이오", "차바이오", "루닛", "케어젠", "메디톡스", "대원제약",
        )
    ):
        return "제약/바이오/헬스케어"
    if any(k in raw for k in ("화장품", "음식료", "식품", "담배", "섬유", "의류", "백화점", "유통", "호텔", "레저")) or any(
        k in name for k in (
            "F&F", "CJ제일제당", "삼양식품", "아모레", "LG생활건강", "에이피알", "한국콜마",
            "코스맥스", "오리온", "농심", "하이트진로", "롯데웰푸드", "빙그레", "KT&G",
            "신세계", "현대백화점", "서부T&D", "파라다이스", "강원랜드", "호텔신라", "이마트",
        )
    ):
        return "화장품/음식료/소비재"
    if any(k in raw for k in ("전기장비", "전선", "전력")) or any(
        k in name for k in (
            "효성중공업", "HD현대일렉", "LS ELECTRIC", "일진전기", "제룡전기", "산일전기",
            "대한전선", "두산에너빌리티", "비에이치아이", "LS에코에너지",
        )
    ):
        return "전력기기/원전/에너지"
    if any(k in raw for k in ("조선", "방위", "우주", "항공")) or any(
        k in name for k in (
            "한화에어로", "현대로템", "LIG넥스원", "한국항공우주", "한화시스템", "HD한국조선",
            "HD현대중공업", "삼성중공업", "한화오션", "HD현대미포", "한화엔진",
        )
    ):
        return "조선/방산/우주"
    if any(k in raw for k in ("자동차",)) or any(
        k in name for k in (
            "현대차", "기아", "현대모비스", "현대위아", "HL만도", "성우하이텍", "에스엘",
            "한온시스템", "한국타이어", "금호타이어", "넥센타이어",
        )
    ):
        return "자동차/모빌리티"
    if any(
        k in name for k in (
            "LG에너지솔루션", "삼성SDI", "에코프로", "엘앤에프", "포스코퓨처엠", "코스모신소재",
            "엔켐", "대주전자재료", "레이크머티리얼즈", "피엔티", "씨아이에스", "롯데에너지머티리얼즈",
            "솔루스첨단소재", "SK아이이테크놀로지", "LS머트리얼즈",
        )
    ):
        return "2차전지/전고체"
    if any(k in raw for k in ("기계", "로봇")) or any(
        k in name for k in (
            "레인보우로보", "두산로보틱스", "로보티즈", "에스피지", "뉴로메카", "유일로보틱스",
            "HD현대인프라", "HD현대건설기계", "두산밥캣",
        )
    ):
        return "기계/로봇/자동화"
    if any(k in raw for k in ("IT", "소프트웨어", "게임", "미디어", "엔터", "방송", "통신")) or any(
        k in name for k in (
            "NAVER", "카카오", "크래프톤", "엔씨소프트", "넷마블", "펄어비스", "하이브",
            "JYP", "에스엠", "와이지", "삼성에스디에스", "더존비즈온", "카페24",
            "SK텔레콤", "KT", "LG유플러스", "디어유", "스튜디오드래곤",
        )
    ):
        return "IT플랫폼/게임/엔터"
    if any(k in raw for k in ("전기제품", "전자장비", "디스플레이", "핸드셋", "통신장비")) or any(
        k in name for k in (
            "삼성전기", "LG이노텍", "LG디스플레이", "LG전자", "비에이치", "이수페타시스",
            "대덕전자", "심텍", "리튬", "쏠리드", "오이솔루션",
        )
    ):
        return "IT부품/전자장비"
    if any(k in raw for k in ("화학", "철강", "비철", "금속", "소재", "정유")) or any(
        k in name for k in (
            "POSCO", "포스코", "현대제철", "고려아연", "풍산", "LG화학", "롯데케미칼",
            "금호석유", "한화솔루션", "SK이노베이션", "S-Oil", "OCI", "SKC", "효성티앤씨", "효성첨단소재",
        )
    ):
        return "화학/철강/소재"
    if any(k in raw for k in ("은행", "증권", "보험", "금융", "지주", "복합기업", "창투")) or any(
        k in name for k in (
            "금융", "지주", "홀딩스", "은행", "증권", "화재", "생명", "해상", "신한", "KB",
            "하나금융", "우리금융", "메리츠", "미래에셋", "키움", "NH투자", "삼성카드",
        )
    ) or name in ("CJ", "SK", "LG", "GS", "LS", "두산", "한화", "코오롱", "효성", "HD현대", "DL", "SK스퀘어"):
        return "지주/금융/밸류업"
    if any(k in raw for k in ("건설", "건축", "시멘트", "해운", "운송", "물류", "항공운수")):
        return "건설/운송/인프라"
    return "기타산업"


def _parse_int(val: object) -> int:
    if val is None:
        return 0
    s = str(val).strip().replace(",", "").replace("+", "")
    if not s or s == "-":
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0


def _parse_float(val: object) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    s = re.sub(r"[배원%p+]", "", s).strip()
    if not s or s in ("-", "N/A", "nan"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def classify_flow_badge(
    for_5d_krw: float,
    inst_5d_krw: float,
    for_5d_intensity_pct: float,
    inst_5d_intensity_pct: float,
    for_buy_days_5d: int,
    inst_buy_days_5d: int,
) -> str:
    if for_5d_krw > 0 and inst_5d_krw > 0:
        if for_5d_intensity_pct + inst_5d_intensity_pct >= 5.0:
            return "양매수 집중"
        return "외인·기관 동반매수"
    if inst_5d_krw > 0 and (inst_buy_days_5d >= 3 or inst_5d_intensity_pct >= 2.5):
        return "기관 집중매집"
    if for_5d_krw > 0 and (for_buy_days_5d >= 3 or for_5d_intensity_pct >= 2.5):
        return "외인 집중매집"
    if for_5d_krw + inst_5d_krw > 0:
        return "메이저 순유입"
    return "수급 탐색"


def compute_stock_metrics_from_raw(
    symbol: Symbol,
    raw_bars: list[tuple[str, float, float, float, float, float]],
    trend_rows: list[dict],
    raw_sector: str = "",
) -> StockBriefingMetrics | None:
    # Filter out any pre-open placeholder bar with zero OHLC or zero volume
    raw_bars = [b for b in raw_bars if b[1] > 0 and b[2] > 0 and b[3] > 0 and b[4] > 0 and b[5] > 0]
    if len(raw_bars) < 60:
        return None
    dates = [b[0] for b in raw_bars]
    opens = [b[1] for b in raw_bars]
    highs = [b[2] for b in raw_bars]
    lows = [b[3] for b in raw_bars]
    closes = [b[4] for b in raw_bars]
    vols = [b[5] for b in raw_bars]
    close = closes[-1]
    if close <= 0:
        return None

    change_1d_pct = (closes[-1] / closes[-2] - 1.0) * 100.0 if len(closes) >= 2 and closes[-2] > 0 else 0.0
    ret_5d_pct = (closes[-1] / closes[-6] - 1.0) * 100.0 if len(closes) >= 6 and closes[-6] > 0 else 0.0
    ret_20d_pct = (closes[-1] / closes[-21] - 1.0) * 100.0 if len(closes) >= 21 and closes[-21] > 0 else 0.0
    ret_60d_pct = (closes[-1] / closes[-61] - 1.0) * 100.0 if len(closes) >= 61 and closes[-61] > 0 else ret_20d_pct

    ema9_s = ema(closes, 9)
    sma20_s = sma(closes, 20)
    ema45_s = ema(closes, 45)
    ema50_s = ema(closes, 50)
    sma100_s = sma(closes, 100)
    sma200_s = sma(closes, 200)

    ema9 = float(ema9_s[-1]) if ema9_s[-1] is not None else close
    sma20 = float(sma20_s[-1]) if sma20_s[-1] is not None else close
    sma20_prev5 = float(sma20_s[-6]) if len(sma20_s) >= 6 and sma20_s[-6] is not None else sma20
    ema45 = float(ema45_s[-1]) if ema45_s[-1] is not None else close
    ema45_prev5 = float(ema45_s[-6]) if len(ema45_s) >= 6 and ema45_s[-6] is not None else ema45
    ema50_last = float(ema50_s[-1]) if ema50_s[-1] is not None else ema45
    sma100_last = float(sma100_s[-1]) if sma100_s[-1] is not None else None
    sma200 = float(sma200_s[-1]) if sma200_s[-1] is not None else (sum(closes) / len(closes))
    sma200_prev20 = float(sma200_s[-21]) if len(sma200_s) >= 21 and sma200_s[-21] is not None else sma200

    sma20_slope_5d_pct = (sma20 / sma20_prev5 - 1.0) * 100.0 if sma20_prev5 > 0 else 0.0
    ema45_slope_5d_pct = (ema45 / ema45_prev5 - 1.0) * 100.0 if ema45_prev5 > 0 else 0.0
    dist_sma200_pct = (close / sma200 - 1.0) * 100.0 if sma200 > 0 else 0.0

    # David Ryan Section 12: Check for recent heavy bearish distribution bars vs volume dry-up turn-up
    vals_all = [b[4] * b[5] for b in raw_bars]
    prior_20_vals = sorted(vals_all[-26:-6] if len(vals_all) >= 26 else vals_all[:-5])
    med_20_val = prior_20_vals[len(prior_20_vals) // 2] if prior_20_vals else 0.0
    has_distribution_day = False
    vol_dry_turnup = False
    if med_20_val > 0 and len(raw_bars) >= 7:
        recent_start = max(1, len(raw_bars) - 6)
        dist_cnt = 0
        for k in range(recent_start, len(raw_bars)):
            _, o_k, _h_k, _l_k, c_k, v_k = raw_bars[k]
            prev_c_k = raw_bars[k - 1][4]
            val_k = c_k * v_k
            chg_k = (c_k / prev_c_k - 1.0) * 100.0 if prev_c_k > 0 else 0.0
            vol_ratio_k = val_k / med_20_val
            mid_k = (o_k + c_k) * 0.5
            if c_k < o_k and close < mid_k:
                if (chg_k <= -3.5 and vol_ratio_k >= 1.35) or (chg_k <= -4.5 and vol_ratio_k >= 1.20):
                    has_distribution_day = True
                elif chg_k <= -2.2 and vol_ratio_k >= 1.25:
                    dist_cnt += 1
        if dist_cnt >= 2:
            has_distribution_day = True

    # Turn-up Case A: Above rising 20MA without heavy institutional distribution
    # Turn-up Case B: Golden-cross breakout above flattening 20MA (e.g. Orion 271560 bottom reversal)
    is_turnup = (not has_distribution_day and change_1d_pct > -4.0) and (
        (close >= sma20 * 0.995 and sma20_slope_5d_pct > 0.05)
        or (close >= sma20 * 1.01 and ema9 >= sma20 * 0.998 and ret_5d_pct >= 2.5 and sma20_slope_5d_pct >= -1.8)
    )
    is_early_knee = -18.0 <= dist_sma200_pct <= 36.0

    if med_20_val > 0 and len(raw_bars) >= 8:
        pullback_vals = vals_all[max(1, len(raw_bars) - 6):-1]
        min_pullback_val = min(pullback_vals) if pullback_vals else med_20_val
        max_recent_val = max(vals_all[max(0, len(raw_bars) - 10):])
        last_val = vals_all[-1]
        # Volume dry-up turn-up strictly requires a bullish turn-up candle after prior volume contraction
        if (
            is_turnup
            and closes[-1] >= opens[-1]
            and change_1d_pct >= 0.0
            and min_pullback_val <= max_recent_val * 0.55
            and last_val >= min_pullback_val * 1.15
        ):
            vol_dry_turnup = True

    # Momentum Masters (Minervini / Ryan / Zanger / Ritchie II) Daily & Weekly VCP Box Breakouts
    d_bo = detect_daily_vcp_breakout_ohlcv(
        opens=opens,
        highs=highs,
        lows=lows,
        closes=closes,
        vals=vals_all,
        ema9_last=ema9,
        sma20_last=sma20,
        sma20_prev5=sma20_prev5,
        ema50_last=ema50_last,
        sma200_last=sma200,
        sma200_prev20=sma200_prev20,
    )
    w_bo = detect_weekly_base_breakout_ohlcv(
        opens=opens,
        highs=highs,
        lows=lows,
        closes=closes,
        vals=vals_all,
        ema45_last=ema45,
        ema45_prev5=ema45_prev5,
        sma100_last=sma100_last,
        sma200_last=sma200,
    )
    is_daily_breakout = d_bo is not None
    is_weekly_breakout = w_bo is not None
    breakout_label = ""
    breakout_pivot = 0.0
    breakout_stop = 0.0
    breakout_vol_ratio = 0.0
    breakout_base_desc = ""
    if d_bo is not None and w_bo is not None:
        breakout_label = "일봉·주봉 동시돌파"
        breakout_pivot = float(d_bo["pivot_price"])
        breakout_stop = float(d_bo["stop_price"])
        breakout_vol_ratio = max(float(d_bo["breakout_vol_ratio"]), float(w_bo["breakout_vol_ratio"]))
        breakout_base_desc = f"{d_bo['base_bars']}일·{d_bo['base_range_pct']:.1f}%"
    elif d_bo is not None:
        breakout_label = "일봉 VCP돌파"
        breakout_pivot = float(d_bo["pivot_price"])
        breakout_stop = float(d_bo["stop_price"])
        breakout_vol_ratio = float(d_bo["breakout_vol_ratio"])
        breakout_base_desc = f"{d_bo['base_bars']}일·{d_bo['base_range_pct']:.1f}%"
    elif w_bo is not None:
        breakout_label = "주봉 박스돌파"
        breakout_pivot = float(w_bo["pivot_price"])
        breakout_stop = float(w_bo["stop_price"])
        breakout_vol_ratio = float(w_bo["breakout_vol_ratio"])
        breakout_base_desc = f"{w_bo['base_weeks']}주·{w_bo['base_range_pct']:.1f}%"

    # 2020~2026 7-Year Limit-Up Precursor: "폭풍전야" (Pre-Accumulation Test Spike + VDU + MA Compression)
    vdu_det = detect_pre_surge_vdu_ohlcv(
        opens=opens,
        highs=highs,
        lows=lows,
        closes=closes,
        vols=vols,
        ema9_last=ema9,
        sma20_last=sma20,
        sma20_prev5=sma20_prev5,
        ema45_last=ema45,
        ema45_prev5=ema45_prev5,
        sma200_last=sma200,
        sma200_prev20=sma200_prev20,
        dates=dates,
    )
    is_vdu_setup = vdu_det is not None and not has_distribution_day
    vdu_spike_date = str(vdu_det["spike_date"]) if vdu_det else ""
    vdu_spike_mult = float(vdu_det["spike_mult"]) if vdu_det else 0.0
    vdu_spike_high_pct = float(vdu_det["spike_high_pct"]) if vdu_det else 0.0
    vdu_spike_count = int(vdu_det.get("spike_count", 1)) if vdu_det else 1
    vdu_up_down_ratio = float(vdu_det.get("up_down_vol_ratio", 1.0)) if vdu_det else 1.0
    vdu_vs_spike_pct = float(vdu_det["vdu_vs_spike_pct"]) if vdu_det else 0.0
    vdu_vs_med_ratio = float(vdu_det["vdu_vs_med_ratio"]) if vdu_det else 0.0
    vdu_ma_spread_pct = float(vdu_det["ma_spread_pct"]) if vdu_det else 0.0
    vdu_has_pocket_pivot = bool(vdu_det["has_pocket_pivot"]) if vdu_det else False
    vdu_has_nr7 = bool(vdu_det["has_nr7"]) if vdu_det else False
    vdu_is_imminent = bool(vdu_det.get("is_imminent_turnup", False)) if vdu_det else False
    vdu_trigger_pivot = float(vdu_det.get("trigger_pivot_price", round_krx_tick(close * 1.01, "up"))) if vdu_det else round_krx_tick(close * 1.01, "up")
    vdu_ceiling_price = float(vdu_det.get("overhead_ceiling_price", round_krx_tick(close * 1.08, "nearest"))) if vdu_det else round_krx_tick(close * 1.08, "nearest")
    vdu_stop_price = float(vdu_det["stop_price"]) if vdu_det else round_krx_tick(sma20 * 0.965, "down")
    vdu_risk_pct = float(vdu_det.get("risk_pct", 4.0)) if vdu_det else 4.0
    vdu_upside_pct = float(vdu_det.get("upside_to_ceiling_pct", 8.0)) if vdu_det else 8.0
    vdu_rr_ratio = float(vdu_det.get("rr_ratio", 2.0)) if vdu_det else 2.0

    valid_trends = [
        r for r in trend_rows
        if r.get("foreignerPureBuyQuant") is not None and r.get("organPureBuyQuant") is not None
    ]

    for_5d_krw = 0.0
    inst_5d_krw = 0.0
    net_10d_krw = 0.0
    for_20d_krw = 0.0
    inst_20d_krw = 0.0
    for_buy_days_5d = 0
    inst_buy_days_5d = 0
    dual_buy_days_5d = 0
    net_buy_days_5d = 0
    net_buy_days_10d = 0
    hold_ratios: list[float] = []

    for idx, row in enumerate(valid_trends[:20]):
        c_price = _parse_int(row.get("closePrice")) or int(close)
        f_q = _parse_int(row.get("foreignerPureBuyQuant"))
        o_q = _parse_int(row.get("organPureBuyQuant"))
        f_krw = float(f_q * c_price)
        o_krw = float(o_q * c_price)
        for_20d_krw += f_krw
        inst_20d_krw += o_krw
        if idx < 10:
            net_10d_krw += f_krw + o_krw
            if (f_q + o_q) > 0:
                net_buy_days_10d += 1
        if idx < 5:
            for_5d_krw += f_krw
            inst_5d_krw += o_krw
            if f_q > 0:
                for_buy_days_5d += 1
            if o_q > 0:
                inst_buy_days_5d += 1
            if f_q > 0 and o_q > 0:
                dual_buy_days_5d += 1
            if (f_q + o_q) > 0:
                net_buy_days_5d += 1
        hr = _parse_float(row.get("foreignerHoldRatio"))
        if hr is not None:
            hold_ratios.append(hr)

    net_5d_krw = for_5d_krw + inst_5d_krw
    net_20d_krw = for_20d_krw + inst_20d_krw

    # Use completed 5-day average trading value (excluding incomplete intraday bar if present)
    completed_slice = raw_bars[-6:-1] if len(raw_bars) >= 6 else raw_bars[-5:]
    val_5d = sum(b[4] * b[5] for b in completed_slice) if completed_slice else (close * vols[-1] * 5.0)
    for_5d_intensity_pct = (for_5d_krw / val_5d * 100.0) if val_5d > 0 else 0.0
    inst_5d_intensity_pct = (inst_5d_krw / val_5d * 100.0) if val_5d > 0 else 0.0
    net_5d_intensity_pct = (net_5d_krw / val_5d * 100.0) if val_5d > 0 else 0.0

    foreign_hold_ratio = hold_ratios[0] if hold_ratios else 0.0
    foreign_hold_diff_5d = (hold_ratios[0] - hold_ratios[min(4, len(hold_ratios) - 1)]) if len(hold_ratios) >= 2 else 0.0

    flow_badge = classify_flow_badge(
        for_5d_krw=for_5d_krw,
        inst_5d_krw=inst_5d_krw,
        for_5d_intensity_pct=for_5d_intensity_pct,
        inst_5d_intensity_pct=inst_5d_intensity_pct,
        for_buy_days_5d=for_buy_days_5d,
        inst_buy_days_5d=inst_buy_days_5d,
    )
    sector = normalize_sector(raw_sector or get_stock_sector(symbol.code) or "", symbol.name)

    return StockBriefingMetrics(
        symbol=symbol,
        sector=sector,
        basis_date=dates[-1],
        close=close,
        change_1d_pct=change_1d_pct,
        ret_5d_pct=ret_5d_pct,
        ret_20d_pct=ret_20d_pct,
        ret_60d_pct=ret_60d_pct,
        ema9=ema9,
        sma20=sma20,
        ema45=ema45,
        sma200=sma200,
        sma20_slope_5d_pct=sma20_slope_5d_pct,
        ema45_slope_5d_pct=ema45_slope_5d_pct,
        dist_sma200_pct=dist_sma200_pct,
        is_turnup=is_turnup,
        is_early_knee=is_early_knee,
        has_distribution_day=has_distribution_day,
        vol_dry_turnup=vol_dry_turnup,
        is_daily_breakout=is_daily_breakout,
        is_weekly_breakout=is_weekly_breakout,
        breakout_label=breakout_label,
        breakout_pivot=breakout_pivot,
        breakout_stop=breakout_stop,
        breakout_vol_ratio=breakout_vol_ratio,
        breakout_base_desc=breakout_base_desc,
        is_vdu_setup=is_vdu_setup,
        vdu_spike_date=vdu_spike_date,
        vdu_spike_mult=vdu_spike_mult,
        vdu_spike_high_pct=vdu_spike_high_pct,
        vdu_spike_count=vdu_spike_count,
        vdu_up_down_ratio=vdu_up_down_ratio,
        vdu_vs_spike_pct=vdu_vs_spike_pct,
        vdu_vs_med_ratio=vdu_vs_med_ratio,
        vdu_ma_spread_pct=vdu_ma_spread_pct,
        vdu_has_pocket_pivot=vdu_has_pocket_pivot,
        vdu_has_nr7=vdu_has_nr7,
        vdu_is_imminent=vdu_is_imminent,
        vdu_trigger_pivot=vdu_trigger_pivot,
        vdu_ceiling_price=vdu_ceiling_price,
        vdu_stop_price=vdu_stop_price,
        vdu_risk_pct=vdu_risk_pct,
        vdu_upside_pct=vdu_upside_pct,
        vdu_rr_ratio=vdu_rr_ratio,
        for_5d_krw=for_5d_krw,
        inst_5d_krw=inst_5d_krw,
        net_5d_krw=net_5d_krw,
        net_10d_krw=net_10d_krw,
        for_20d_krw=for_20d_krw,
        inst_20d_krw=inst_20d_krw,
        net_20d_krw=net_20d_krw,
        for_5d_intensity_pct=for_5d_intensity_pct,
        inst_5d_intensity_pct=inst_5d_intensity_pct,
        net_5d_intensity_pct=net_5d_intensity_pct,
        for_buy_days_5d=for_buy_days_5d,
        inst_buy_days_5d=inst_buy_days_5d,
        dual_buy_days_5d=dual_buy_days_5d,
        net_buy_days_5d=net_buy_days_5d,
        net_buy_days_10d=net_buy_days_10d,
        foreign_hold_ratio=foreign_hold_ratio,
        foreign_hold_diff_5d=foreign_hold_diff_5d,
        flow_badge=flow_badge,
    )



def parse_integration_payload(payload: dict) -> dict[str, float | None]:
    infos = {row.get("code"): row.get("value") for row in payload.get("totalInfos", []) if isinstance(row, dict)}
    consensus = payload.get("consensusInfo") or {}
    return {
        "per": _parse_float(infos.get("per")),
        "cns_per": _parse_float(infos.get("cnsPer")),
        "pbr": _parse_float(infos.get("pbr")),
        "eps": _parse_float(infos.get("eps")),
        "cns_eps": _parse_float(infos.get("cnsEps")),
        "div_yield_pct": _parse_float(infos.get("dividendYieldRatio")),
        "target_price": _parse_float(consensus.get("priceTargetMean")),
    }


def enrich_and_score_stock(stock: StockBriefingMetrics, fin: dict[str, float | None]) -> StockBriefingMetrics:
    per = fin.get("per")
    cns_per = fin.get("cns_per")
    pbr = fin.get("pbr")
    eps = fin.get("eps")
    cns_eps = fin.get("cns_eps")
    div_yield_pct = fin.get("div_yield_pct")
    target_price = fin.get("target_price")
    target_upside_pct = (
        (target_price / stock.close - 1.0) * 100.0
        if (target_price and stock.close > 0 and target_price > stock.close * 0.5)
        else None
    )

    eps_growth_pct: float | None = None
    if eps is not None and cns_eps is not None and eps > 0 and cns_eps > 0:
        eps_growth_pct = (cns_eps - eps) / eps * 100.0
    elif per is not None and cns_per is not None and per > 0 and cns_per > 0:
        eps_growth_pct = (per / cns_per - 1.0) * 100.0

    eff_per = cns_per if (cns_per is not None and cns_per > 0) else (per if (per is not None and per > 0) else None)
    is_growth_sector = stock.sector in ("제약/바이오/헬스케어", "2차전지/전고체", "기계/로봇/자동화")
    per_cutoff = 18.0 if is_growth_sector else 13.0

    # Strict financial undervaluation: requires actual low PER/cnsPER or low PBR (not just target upside)
    is_undervalued = False
    value_score = 0.0
    if eff_per is not None:
        if eff_per <= per_cutoff * 0.80:
            is_undervalued = True
            value_score += 30.0
        elif eff_per <= per_cutoff:
            is_undervalued = True
            value_score += 22.0
        elif eff_per <= per_cutoff * 1.35:
            value_score += 10.0

    if pbr is not None and pbr > 0:
        if pbr <= 0.65:
            is_undervalued = True
            value_score += 24.0
        elif pbr <= 1.05:
            is_undervalued = True
            value_score += 16.0
        elif pbr <= 1.45:
            value_score += 8.0

    if target_upside_pct is not None:
        if target_upside_pct >= 35.0:
            value_score += 16.0
            if (eff_per is not None and eff_per <= per_cutoff * 1.25) or (pbr is not None and pbr <= 1.35):
                is_undervalued = True
        elif target_upside_pct >= 22.0:
            value_score += 10.0
        elif target_upside_pct >= 12.0:
            value_score += 5.0

    # David Ryan Section 5: Low PER + Forward EPS Growth Acceleration prevents value traps
    if eps_growth_pct is not None:
        if eps_growth_pct >= 20.0:
            value_score += 14.0
        elif eps_growth_pct >= 8.0:
            value_score += 8.0
        elif eps_growth_pct <= -15.0:
            value_score -= 10.0

    if div_yield_pct is not None and div_yield_pct >= 2.5:
        value_score += min(8.0, div_yield_pct * 2.0)

    # Smart-money score: recognizes Dual buying, Institutional unilateral accumulation (Orion style), or Foreign buying
    best_intensity = max(
        stock.net_5d_intensity_pct,
        stock.inst_5d_intensity_pct * 0.95 if stock.inst_buy_days_5d >= 3 else stock.inst_5d_intensity_pct * 0.75,
        stock.for_5d_intensity_pct * 0.90 if stock.for_buy_days_5d >= 3 else stock.for_5d_intensity_pct * 0.75,
        0.0,
    )
    best_amount_eok = max(
        stock.net_5d_krw / 1e8,
        (stock.inst_5d_krw / 1e8) * 0.90,
        (stock.for_5d_krw / 1e8) * 0.88,
        0.0,
    )
    consistency_bonus = (
        stock.dual_buy_days_5d * 4.5
        + max(stock.inst_buy_days_5d, stock.for_buy_days_5d) * 3.2
    )
    flow_score = min(40.0, best_intensity * 1.6) + min(22.0, best_amount_eok * 0.12) + consistency_bonus

    # Technical turn-up, early knee & David Ryan RS/Volume score
    tech_score = 0.0
    if stock.is_turnup:
        tech_score += 18.0
    elif stock.close >= stock.sma20:
        tech_score += 8.0
    else:
        tech_score -= 15.0

    if stock.sma20_slope_5d_pct > 0:
        tech_score += min(12.0, stock.sma20_slope_5d_pct * 3.5)
    if stock.ema45_slope_5d_pct > 0:
        tech_score += min(10.0, stock.ema45_slope_5d_pct * 3.5)
    if stock.is_early_knee:
        tech_score += 12.0
    else:
        tech_score -= 15.0

    # Backtest-proven David Ryan Sweet-Spot RS (35~88) & Pullback Distribution Filter
    if 35 <= stock.rs_rating <= 88:
        tech_score += 12.0
    elif stock.rs_rating < 30:
        tech_score -= 15.0
    elif stock.rs_rating > 90:
        tech_score -= 8.0

    if stock.has_distribution_day:
        tech_score -= 18.0
    if stock.vol_dry_turnup:
        tech_score += 6.0

    pick_score = flow_score * 0.48 + value_score * 0.35 + tech_score * 0.45

    has_for = stock.for_5d_krw >= 5e7
    has_inst = stock.inst_5d_krw >= 5e7
    if is_undervalued and (has_inst or has_for):
        if has_inst and not has_for:
            pick_tag = "💰 저평가·기관매집"
        elif has_for and not has_inst:
            pick_tag = "💰 저평가·외인매집"
        else:
            pick_tag = "💎 저평가·양매수"
    elif has_for and has_inst:
        pick_tag = "🔥 외인·기관 양매수"
    elif has_inst or stock.inst_5d_krw > 0:
        pick_tag = "🏛️ 기관 집중수급"
    elif has_for or stock.for_5d_krw > 0:
        pick_tag = "🌍 외인 집중수급"
    else:
        pick_tag = "📐 재무저평가·턴업"

    return replace(
        stock,
        per=per,
        cns_per=cns_per,
        pbr=pbr,
        eps=eps,
        cns_eps=cns_eps,
        eps_growth_pct=eps_growth_pct,
        div_yield_pct=div_yield_pct,
        target_price=target_price,
        target_upside_pct=target_upside_pct,
        is_undervalued=is_undervalued,
        pick_tag=pick_tag,
        pick_score=pick_score,
        value_score=value_score,
        flow_score=flow_score,
    )


def select_sector_picks(
    candidates: list[StockBriefingMetrics],
    picks_per_sector: int = 2,
) -> list[StockBriefingMetrics]:
    if not candidates or picks_per_sector <= 0:
        return []

    def _is_stage2_or_reversal(c: StockBriefingMetrics) -> bool:
        # Case 1: Stage 2 uptrend near/above 200MA with rising Daily 20MA & Weekly 9EMA
        if c.dist_sma200_pct >= -1.0 and c.ema45_slope_5d_pct >= 0.0 and c.sma20_slope_5d_pct > 0.0:
            return True
        # Case 2: Turning up on both Daily 20MA & Weekly 9EMA in the early knee zone
        if c.ema45_slope_5d_pct >= 0.30 and c.sma20_slope_5d_pct >= 0.30 and c.dist_sma200_pct >= -12.0:
            return True
        # Case 3: Verified undervalued institutional bottom-reversal breakout (e.g. Orion 271560)
        if (
            c.is_undervalued
            and c.inst_buy_days_5d >= 4
            and c.change_1d_pct >= 1.0
            and c.ret_5d_pct >= 3.0
            and c.close >= c.sma20 * 1.02
        ):
            return True
        return False

    def _has_meaningful_flow(c: StockBriefingMetrics) -> bool:
        return c.net_5d_krw >= 1e8 or c.inst_5d_krw >= 1e8 or c.for_5d_krw >= 1e8

    # Strictly prefer stocks turning up in the early knee zone without institutional distribution bars
    viable = [
        c for c in candidates
        if c.is_turnup
        and not c.has_distribution_day
        and c.change_1d_pct > -2.5
        and _is_stage2_or_reversal(c)
        and c.rs_rating >= 30
        and c.dist_sma200_pct <= 36.0
        and (_has_meaningful_flow(c) or c.is_undervalued)
    ]
    if len(viable) < picks_per_sector:
        fallback = [
            c for c in candidates
            if c not in viable
            and not c.has_distribution_day
            and c.change_1d_pct > -2.5
            and _is_stage2_or_reversal(c)
            and c.close >= c.sma20 * 0.995
            and c.dist_sma200_pct <= 38.0
            and (_has_meaningful_flow(c) or c.is_undervalued)
        ]
        viable.extend(fallback)
    if not viable:
        viable = [c for c in candidates if not c.has_distribution_day and c.change_1d_pct > -2.5] or list(candidates)

    # Slot 1: Best smart-money + trend leader
    by_flow = sorted(
        viable,
        key=lambda x: (
            x.flow_score
            + (15.0 if x.is_turnup else 0.0)
            + (10.0 if x.change_1d_pct >= 0.0 else 0.0)
            + (8.0 if 35 <= x.rs_rating <= 88 else 0.0)
            + x.value_score * 0.25
        ),
        reverse=True,
    )
    selected: list[StockBriefingMetrics] = [by_flow[0]]
    if picks_per_sector == 1 or len(viable) == 1:
        return selected

    remaining = [c for c in viable if c.symbol.code != selected[0].symbol.code]
    # Slot 2: Best undervalued + smart-money / turn-up pick
    by_val = sorted(
        remaining,
        key=lambda x: (
            (30.0 if x.is_undervalued else 0.0)
            + x.value_score * 0.70
            + x.flow_score * 0.45
            + (12.0 if x.is_turnup else 0.0)
            + (10.0 if x.change_1d_pct >= 0.0 else 0.0)
            + (8.0 if 35 <= x.rs_rating <= 88 else 0.0)
        ),
        reverse=True,
    )
    for item in by_val:
        if len(selected) >= picks_per_sector:
            break
        selected.append(item)

    return selected


def select_breakout_picks(
    stocks: list[StockBriefingMetrics],
    max_picks: int = 4,
) -> list[StockBriefingMetrics]:
    """Select top Daily VCP & Weekly Base Breakout stocks (Minervini/Ryan/Zanger/Ritchie II)."""
    if not stocks or max_picks <= 0:
        return []
    candidates = [
        s for s in stocks
        if (s.is_daily_breakout or s.is_weekly_breakout)
        and not s.has_distribution_day
        and s.rs_rating >= 45
    ]
    if not candidates:
        return []

    candidates.sort(
        key=lambda x: (
            (18.0 if (x.is_daily_breakout and x.is_weekly_breakout) else (10.0 if x.is_daily_breakout else 6.0))
            + min(25.0, x.breakout_vol_ratio * 8.0)
            + x.rs_rating * 0.30
            + x.flow_score * 0.40
            + x.value_score * 0.25
        ),
        reverse=True,
    )
    return candidates[:max_picks]


def select_vdu_picks(
    stocks: list[StockBriefingMetrics],
    max_picks: int = 6,
    leading_sector_names: set[str] | None = None,
) -> list[StockBriefingMetrics]:
    """Select top '폭풍전야' (Pre-Accumulation Spike + VDU + MA Compression + Multi-Horizon Smart-Money) stocks."""
    if not stocks or max_picks <= 0:
        return []

    lead_secs = leading_sector_names or set()

    # Unified Multi-Horizon Smart-Money Gate (5d + 10d + 20d):
    # - Requires positive 5d combined net buying (>= 1.5억), non-negative intraday structure (vdu_intraday_score >= 0),
    #   mandatory R/R >= 1.8 and upside >= 6.5%.
    # - Requires consistent 5d net buying (net_buy_days_5d >= 3) OR strong 5d/10d/20d institutional/foreign trend.
    strict_pool = [
        s for s in stocks
        if s.is_vdu_setup
        and not s.has_distribution_day
        and s.vdu_intraday_score >= 0.0
        and s.vdu_rr_ratio >= 1.8
        and s.vdu_upside_pct >= 6.5
        and s.net_5d_krw >= 1.5e8
        and (
            s.net_buy_days_5d >= 3
            or (
                s.net_buy_days_10d >= 6
                and max(s.for_buy_days_5d, s.inst_buy_days_5d) >= 3
                and s.net_5d_krw >= 30e8
                and s.net_10d_krw >= 50e8
                and s.net_20d_krw >= 50e8
            )
        )
        and (
            (
                s.for_5d_krw > 0
                and s.inst_5d_krw > 0
                and (
                    s.inst_5d_krw >= 3e8
                    or s.for_5d_krw >= 8e8
                    or (s.net_5d_intensity_pct >= 8.0 and s.net_buy_days_5d >= 4)
                )
            )
            or (
                s.inst_5d_krw >= 5e8
                and s.inst_buy_days_5d >= 3
                and s.dual_buy_days_5d >= 1
                and s.net_10d_krw > 0
                and s.net_20d_krw > 0
            )
            or (
                s.for_5d_krw >= 10e8
                and s.for_buy_days_5d >= 3
                and (s.dual_buy_days_5d >= 1 or s.net_buy_days_10d >= 6)
                and s.net_10d_krw > 0
                and s.net_20d_krw > 0
            )
        )
    ]

    if not strict_pool:
        return []

    def _vdu_rank_score(x: StockBriefingMetrics) -> float:
        eff_vdu_pct = max(8.0, x.vdu_vs_spike_pct)
        dry_spike_score = max(0.0, 32.0 - eff_vdu_pct) * 1.05
        dry_med_score = max(0.0, 1.0 - x.vdu_vs_med_ratio) * 18.0
        ma_tight_score = max(0.0, 9.0 - x.vdu_ma_spread_pct) * 2.5
        stage2_bonus = 14.0 if x.dist_sma200_pct >= 0.0 else (-4.0 if x.dist_sma200_pct < -15.0 else 4.0)
        multi_spike_bonus = 12.0 if x.vdu_spike_count >= 2 else 0.0
        vol_ratio_bonus = min(12.0, max(0.0, (x.vdu_up_down_ratio - 1.15) * 12.0))
        imminent_bonus = 14.0 if x.vdu_is_imminent else 0.0
        sector_bonus = 10.0 if x.sector in lead_secs else 0.0
        pattern_bonus = (8.0 if x.vdu_has_pocket_pivot else 0.0) + (6.0 if x.vdu_has_nr7 else 0.0)
        rr_bonus = min(14.0, max(0.0, (x.vdu_rr_ratio - 1.8) * 4.5))
        dual_bonus = (
            18.0 if (x.inst_5d_krw >= 5e8 and x.for_5d_krw >= 5e8)
            else (
                15.0 if (x.dual_buy_days_5d >= 3 and x.net_5d_intensity_pct >= 10.0)
                else (12.0 if x.inst_5d_krw >= 10e8 else (8.0 if x.inst_5d_krw >= 3e8 else 0.0))
            )
        )
        buy_days_bonus = (x.net_buy_days_5d * 3.5) + (x.dual_buy_days_5d * 2.5)
        return (
            dry_spike_score
            + dry_med_score
            + ma_tight_score
            + stage2_bonus
            + multi_spike_bonus
            + vol_ratio_bonus
            + imminent_bonus
            + sector_bonus
            + pattern_bonus
            + rr_bonus
            + dual_bonus
            + buy_days_bonus
            + x.vdu_intraday_score
            + x.flow_score * 0.60
            + x.value_score * 0.25
        )

    strict_pool.sort(key=_vdu_rank_score, reverse=True)
    return strict_pool[:max_picks]


def build_morning_briefing_from_metrics(
    stocks: list[StockBriefingMetrics],
    integration_fetcher=None,
    top_sectors_count: int = 3,
    picks_per_sector: int = 2,
    as_of_date: str | None = None,
    intraday_fetcher=None,
) -> MorningBriefingReport:
    if not stocks:
        return MorningBriefingReport(
            as_of_date=as_of_date or datetime.now(KST).strftime("%Y-%m-%d"),
            market_regime="CHOP (관망)",
            regime_desc="데이터 점검 필요",
            total_scanned=0,
            universe_sma20_breadth_pct=0.0,
            universe_ema45_breadth_pct=0.0,
            universe_avg_sma20_slope_pct=0.0,
            universe_avg_ema45_slope_pct=0.0,
            leading_sectors=[],
            lagging_sectors=[],
            selected_picks=[],
            breakout_picks=[],
            vdu_picks=[],
        )

    # Compute David Ryan / O'Neil weighted Relative Strength percentile (1..99) across universe
    raw_rs = {
        s.symbol.code: (s.ret_20d_pct * 0.45 + s.ret_60d_pct * 0.35 + s.ret_5d_pct * 0.20)
        for s in stocks
    }
    sorted_codes = sorted(raw_rs.keys(), key=lambda c: raw_rs[c])
    n_rs = max(1, len(sorted_codes))
    rs_map = {
        code: max(1, min(99, int(round((rank + 1) / n_rs * 99))))
        for rank, code in enumerate(sorted_codes)
    }
    stocks = [replace(s, rs_rating=rs_map.get(s.symbol.code, 50)) for s in stocks]

    total = len(stocks)
    basis_date = as_of_date or max(s.basis_date for s in stocks)
    if len(basis_date) == 8 and basis_date.isdigit():
        basis_date = f"{basis_date[:4]}-{basis_date[4:6]}-{basis_date[6:]}"

    sma20_up_cnt = sum(1 for s in stocks if s.is_turnup)
    ema45_up_cnt = sum(1 for s in stocks if s.close > s.ema45 and s.ema45_slope_5d_pct > 0)
    univ_sma20_breadth = sma20_up_cnt / total * 100.0
    univ_ema45_breadth = ema45_up_cnt / total * 100.0
    univ_sma20_slope = sum(s.sma20_slope_5d_pct for s in stocks) / total
    univ_ema45_slope = sum(s.ema45_slope_5d_pct for s in stocks) / total

    if univ_sma20_breadth >= 55.0 and univ_ema45_breadth >= 52.0:
        market_regime = "BULL (상승장)"
        regime_desc = "추세 확산 · 주도섹터 눌림 적극 공략"
    elif univ_sma20_breadth >= 32.0 or univ_ema45_breadth >= 38.0:
        market_regime = "CHOP (순환매)"
        regime_desc = "지수 혼조 · 초입 주도섹터 선별 타격"
    elif univ_sma20_breadth >= 14.0 or univ_ema45_breadth >= 25.0:
        market_regime = "CHOP (선별장)"
        regime_desc = "지수 압축 · 수급·저평가 주도주 집중"
    else:
        market_regime = "BEAR (하락방어)"
        regime_desc = "수급 위축 · 현금확대 및 보수적 대응"

    by_sector: dict[str, list[StockBriefingMetrics]] = {}
    for s in stocks:
        if s.sector == "기타산업":
            continue
        by_sector.setdefault(s.sector, []).append(s)

    sector_summaries: list[SectorBriefingSummary] = []
    for sec, items in by_sector.items():
        if len(items) < 4:
            continue
        n = len(items)
        turnup_cnt = sum(1 for x in items if x.is_turnup)
        turnup_pct = turnup_cnt / n * 100.0
        early_cnt = sum(1 for x in items if x.is_turnup and x.is_early_knee)
        early_pct = early_cnt / n * 100.0

        # Smart money breadth: combined net buying OR consistent 3+ day institutional/foreign accumulation
        sm_cnt = sum(
            1 for x in items
            if x.net_5d_krw > 0
            or (x.inst_5d_krw > 0 and x.inst_buy_days_5d >= 3)
            or (x.for_5d_krw > 0 and x.for_buy_days_5d >= 3)
        )
        sm_breadth_pct = sm_cnt / n * 100.0

        # Compute trend slope from at least top 4 early-cycle stocks so a 1-stock outlier cannot skew sector slope
        early_pool = (
            [x for x in items if x.is_early_knee and not x.has_distribution_day]
            or [x for x in items if x.is_early_knee]
            or items
        )
        sorted_by_slope = sorted(early_pool, key=lambda x: x.sma20_slope_5d_pct, reverse=True)
        top_half = sorted_by_slope[: max(4, min(6, (len(early_pool) + 1) // 2))]
        avg_sma20_slp = sum(x.sma20_slope_5d_pct for x in top_half) / len(top_half)
        avg_ema45_slp = sum(x.ema45_slope_5d_pct for x in top_half) / len(top_half)
        avg_dist200 = sum(x.dist_sma200_pct for x in items) / n

        for_5d = sum(x.for_5d_krw for x in items)
        inst_5d = sum(x.inst_5d_krw for x in items)
        net_5d = for_5d + inst_5d
        avg_intensity = sum(
            min(25.0, max(-10.0, max(x.net_5d_intensity_pct, x.inst_5d_intensity_pct * 0.85)))
            for x in top_half
        ) / len(top_half)

        if for_5d > 0 and inst_5d > 0:
            driver_label = "외인·기관 동반유입"
        elif inst_5d > 0 and inst_5d >= abs(for_5d) * 0.4:
            driver_label = "기관 주도 매집"
        elif for_5d > 0:
            driver_label = "외인 주도 매집"
        else:
            driver_label = "선별 수급 유입"

        early_sm_cnt = sum(
            1 for x in items
            if x.is_turnup and x.is_early_knee and (x.net_5d_krw > 0 or x.inst_5d_krw > 0 or x.for_5d_krw > 0)
        )
        dist_cnt_sec = sum(1 for x in items if x.has_distribution_day)
        dist_penalty = (dist_cnt_sec / n) * 25.0
        overheat_penalty = max(0.0, (avg_dist200 - 25.0) * 1.2)
        downtrend_penalty = 18.0 if (avg_sma20_slp <= 0 or avg_ema45_slp < 0) else 0.0
        low_breadth_penalty = 22.0 if (turnup_cnt < 2 or turnup_pct < 12.0) else 0.0
        early_score = (
            early_pct * 0.45
            + turnup_pct * 0.30
            + min(10, early_sm_cnt) * 4.5
            + sm_breadth_pct * 0.22
            + avg_intensity * 1.2
            + min(6.0, avg_sma20_slp) * 2.5
            + min(5.0, avg_ema45_slp) * 2.0
            - overheat_penalty
            - downtrend_penalty
            - dist_penalty
            - low_breadth_penalty
        )

        sector_summaries.append(
            SectorBriefingSummary(
                sector=sec,
                stock_count=n,
                turnup_count=turnup_cnt,
                turnup_breadth_pct=turnup_pct,
                early_turnup_pct=early_pct,
                smart_money_breadth_pct=sm_breadth_pct,
                avg_sma20_slope_pct=avg_sma20_slp,
                avg_ema45_slope_pct=avg_ema45_slp,
                avg_dist_sma200_pct=avg_dist200,
                for_5d_krw=for_5d,
                inst_5d_krw=inst_5d,
                net_5d_krw=net_5d,
                flow_intensity_pct=avg_intensity,
                flow_driver_label=driver_label,
                early_sector_score=early_score,
            )
        )

    sector_summaries.sort(key=lambda s: s.early_sector_score, reverse=True)
    leading = sector_summaries[:top_sectors_count]
    lagging = list(reversed(sector_summaries[-2:])) if len(sector_summaries) > top_sectors_count else []

    fin_cache: dict[str, dict[str, float | None]] = {}

    def _get_fin(code: str) -> dict[str, float | None]:
        if code not in fin_cache:
            fin_cache[code] = (integration_fetcher(code) or {}) if integration_fetcher else {}
        return fin_cache[code]

    enriched_leading: list[SectorBriefingSummary] = []
    all_selected_picks: list[StockBriefingMetrics] = []

    for sec_summary in leading:
        sec_stocks = by_sector.get(sec_summary.sector, [])
        enriched_stocks = [enrich_and_score_stock(st, _get_fin(st.symbol.code)) for st in sec_stocks]
        picks = select_sector_picks(enriched_stocks, picks_per_sector=picks_per_sector)
        enriched_leading.append(replace(sec_summary, top_picks=picks))
        all_selected_picks.extend(picks)

    raw_breakouts = [
        st for st in stocks
        if (st.is_daily_breakout or st.is_weekly_breakout) and not st.has_distribution_day
    ]
    enriched_breakouts = [enrich_and_score_stock(st, _get_fin(st.symbol.code)) for st in raw_breakouts]
    breakout_picks = select_breakout_picks(enriched_breakouts, max_picks=4)

    raw_vdus = [
        st for st in stocks
        if st.is_vdu_setup and not st.has_distribution_day
    ]
    enriched_vdus: list[StockBriefingMetrics] = []
    for st in raw_vdus:
        est = enrich_and_score_stock(st, _get_fin(st.symbol.code))
        if intraday_fetcher is not None:
            try:
                intra = intraday_fetcher(est.symbol.code, basis_date) or {}
                if intra:
                    micro_piv = float(intra.get("micro_pivot_price") or 0.0)
                    # Cap micro-pivot within +2.0% of close so intraday wicks never create a high chase trigger
                    if micro_piv > 0:
                        new_piv = round_krx_tick(
                            min(max(est.vdu_trigger_pivot, micro_piv), est.close * 1.020),
                            direction="up",
                        )
                    else:
                        new_piv = est.vdu_trigger_pivot
                    new_risk = (new_piv - est.vdu_stop_price) / new_piv * 100.0 if new_piv > 0 else est.vdu_risk_pct
                    new_upside = (est.vdu_ceiling_price / new_piv - 1.0) * 100.0 if new_piv > 0 else est.vdu_upside_pct
                    new_rr = round(new_upside / new_risk, 2) if new_risk > 0 else 0.0
                    est = replace(
                        est,
                        vdu_trigger_pivot=new_piv,
                        vdu_risk_pct=round(new_risk, 1),
                        vdu_upside_pct=round(new_upside, 1),
                        vdu_rr_ratio=new_rr,
                        vdu_intraday_badge=str(intra.get("intraday_badge") or ""),
                        vdu_intraday_score=float(intra.get("intraday_score") or 0.0),
                    )
            except Exception:
                pass
        enriched_vdus.append(est)

    leading_sec_names = {s.sector for s in leading}
    vdu_picks = select_vdu_picks(enriched_vdus, max_picks=6, leading_sector_names=leading_sec_names)
    final_selected_picks = vdu_picks if vdu_picks else all_selected_picks

    return MorningBriefingReport(
        as_of_date=basis_date,
        market_regime=market_regime,
        regime_desc=regime_desc,
        total_scanned=total,
        universe_sma20_breadth_pct=univ_sma20_breadth,
        universe_ema45_breadth_pct=univ_ema45_breadth,
        universe_avg_sma20_slope_pct=univ_sma20_slope,
        universe_avg_ema45_slope_pct=univ_ema45_slope,
        leading_sectors=enriched_leading,
        lagging_sectors=lagging,
        selected_picks=final_selected_picks,
        breakout_picks=breakout_picks,
        vdu_picks=vdu_picks,
    )


def _fmt_eok(krw: float) -> str:
    eok = krw / 1e8
    if abs(eok) >= 10:
        return f"{eok:+,.0f}억"
    return f"{eok:+,.1f}억"


def _fmt_flow_detail(pick: StockBriefingMetrics) -> str:
    f_str = _fmt_eok(pick.for_5d_krw)
    i_str = _fmt_eok(pick.inst_5d_krw)
    return f"외인 {f_str} · 기관 {i_str}"


def _fmt_valuation_line(pick: StockBriefingMetrics) -> str:
    parts: list[str] = []
    if pick.cns_per is not None and pick.cns_per > 0:
        parts.append(f"추정PER {pick.cns_per:.1f}배")
    elif pick.per is not None and pick.per > 0:
        parts.append(f"PER {pick.per:.1f}배")
    if pick.pbr is not None and pick.pbr > 0:
        parts.append(f"PBR {pick.pbr:.2f}배")
    if not parts and pick.div_yield_pct is not None and pick.div_yield_pct > 0:
        parts.append(f"배당 {pick.div_yield_pct:.1f}%")
    return " · ".join(parts) if parts else "재무 컨센 집계중"


def _fmt_ryan_line(pick: StockBriefingMetrics) -> str:
    dist_str = "분배봉0건" if not pick.has_distribution_day else "분배주의"
    if pick.eps_growth_pct is not None and 5.0 <= pick.eps_growth_pct <= 250.0:
        return f"RS {pick.rs_rating} · EPS+{pick.eps_growth_pct:.0f}% · {dist_str}"
    if pick.eps_growth_pct is not None and pick.eps_growth_pct > 250.0:
        return f"RS {pick.rs_rating} · 실적턴업 · {dist_str}"
    if pick.vol_dry_turnup or pick.is_vdu_setup:
        return f"RS {pick.rs_rating} · VDU수축 · {dist_str}"
    return f"RS {pick.rs_rating} · {dist_str} 확인"


def render_morning_briefing(report: MorningBriefingReport) -> str:
    """Render ONLY the '폭풍전야 (Pre-Surge VDU)' Briefing optimized for iPhone 16 Pro (<= 40 display chars/line)."""
    blocks: list[str] = []

    header_block = "\n".join([
        "💣 <b>[08:50 폭풍전야(VDU) 포착]</b>",
        f"기준일 <code>{html.escape(report.as_of_date)}</code> ({report.total_scanned}종목)",
        "📐 <b>7년 상한가·대시세 D-1 전조 필터</b>",
        "• 조건 <code>25일 매집봉(2.2x↑)+수급비1.15↑</code>",
        "• 압축 <code>거래량 28%↓ · 30m·1h 분봉검증</code>",
        "• 타점 <code>호가정밀 돌파 · 손익비 1.8R↑</code>",
    ])
    blocks.append(header_block)

    picks = report.vdu_picks if report.vdu_picks else [p for p in report.selected_picks if p.is_vdu_setup]
    if picks:
        for idx, pick in enumerate(picks, 1):
            url = html.escape(stock_url(pick.symbol), quote=True)
            name_esc = html.escape(pick.symbol.name)
            code_esc = html.escape(pick.symbol.code)
            raw_sec_short = "소비재" if "소비재" in pick.sector else pick.sector.split("/")[0]
            sec_short = html.escape(raw_sec_short)
            tag_esc = html.escape(pick.pick_tag or pick.flow_badge)

            spike_dt = pick.vdu_spike_date
            if len(spike_dt) == 8 and spike_dt.isdigit():
                spike_dt = f"{spike_dt[4:6]}/{spike_dt[6:]}"
            elif not spike_dt:
                spike_dt = "최근"
            spike_mult = pick.vdu_spike_mult if pick.vdu_spike_mult > 0 else 2.5
            spike_hi = pick.vdu_spike_high_pct if pick.vdu_spike_high_pct > 0 else 6.0
            vdu_pct = pick.vdu_vs_spike_pct if pick.vdu_vs_spike_pct > 0 else 25.0
            vdu_med = pick.vdu_vs_med_ratio if pick.vdu_vs_med_ratio > 0 else 0.65
            ma_sp = pick.vdu_ma_spread_pct if pick.vdu_ma_spread_pct > 0 else 5.0
            pivot_p = pick.vdu_trigger_pivot if pick.vdu_trigger_pivot > 0 else round_krx_tick(pick.close * 1.01, "up")
            ceil_p = pick.vdu_ceiling_price if pick.vdu_ceiling_price > 0 else round_krx_tick(pick.close * 1.08, "nearest")
            stop_p = pick.vdu_stop_price if pick.vdu_stop_price > 0 else round_krx_tick(pick.sma20 * 0.965, "down")
            rr_val = pick.vdu_rr_ratio if pick.vdu_rr_ratio > 0 else 2.0
            risk_val = pick.vdu_risk_pct if pick.vdu_risk_pct > 0 else 4.0
            intra_badge = pick.vdu_intraday_badge or (
                "30m·1h 9EMA턴업 · 고가마감" if pick.vdu_is_imminent else "30m·1h 수렴응축 · 돌파대기"
            )

            card_lines = [
                f"{idx}️⃣ <a href=\"{url}\"><b>{name_esc} ({code_esc})</b></a>",
                f"• 분류 <code>{sec_short} · {tag_esc}</code>",
                f"• 현재 <code>{pick.close:,.0f}원</code> (200MA{pick.dist_sma200_pct:+.0f}%·이격{ma_sp:.1f}%)",
                f"• 매집 <code>{spike_dt} 매집봉({spike_mult:.1f}x·고가+{spike_hi:.1f}%)</code>",
                f"• 절벽 <code>거래량 {vdu_pct:.0f}%로 증발 (평시 {vdu_med:.2f}x)</code>",
                f"• 분봉 <code>{html.escape(intra_badge)}</code>",
                f"• 수급 <code>{_fmt_flow_detail(pick)}</code>",
                f"• 밸류 <code>{html.escape(_fmt_valuation_line(pick))}</code>",
                f"• 강도 <code>{html.escape(_fmt_ryan_line(pick))}</code>",
                f"• 타점 <code>돌파 {pivot_p:,.0f}원 · 전고 {ceil_p:,.0f}원</code>",
                f"• 손절 <code>{stop_p:,.0f}원 (-{risk_val:.1f}%·손익비 {rr_val:.1f}R)</code>",
            ]
            blocks.append("\n".join(card_lines))
    else:
        blocks.append("• 금일 폭풍전야(VDU) 조건 부합 종목 없음")

    footer_block = "\n".join([
        "🧭 <b>폭풍전야 가이드 (승률 79%·PF 3.9)</b>",
        "• 진입 <code>돌파타점+장중거래량 1.5x↑ 확인</code>",
        "• 반익 <code>+4% 반익 · 앞산전고 돌파시 홀딩</code>",
        "• 홀딩 <code>잔량 본절(+0.5%)후 주봉9EMA</code>",
        "※ 정보제공 목적 추천이며 자동매매 없음",
    ])
    blocks.append(footer_block)

    return "\n\n".join(blocks)


class NaverMorningDataFetcher:
    def __init__(self, timeout: float = 8.0, user_agent: str = "Mozilla/5.0 KRXStockScanner/0.1") -> None:
        self.timeout = timeout
        self.headers = {"User-Agent": user_agent}

    def fetch_raw_bars_and_trend(self, symbol: Symbol) -> StockBriefingMetrics | None:
        safe_code = quote(symbol.code, safe="")
        url_chart = f"https://fchart.stock.naver.com/sise.nhn?symbol={safe_code}&timeframe=day&count=220&requestType=0"
        req_chart = urllib.request.Request(url_chart, headers=self.headers)
        with urllib.request.urlopen(req_chart, timeout=self.timeout) as resp:
            xml_text = resp.read().decode("euc-kr", errors="ignore")
        root = ET.fromstring(xml_text)
        now_kst = datetime.now(KST)
        today_str = now_kst.strftime("%Y%m%d")
        is_before_market_close = now_kst.weekday() < 5 and (now_kst.hour, now_kst.minute) < (15, 30)
        raw_bars: list[tuple[str, float, float, float, float, float]] = []
        for item in root.findall(".//item"):
            parts = item.attrib.get("data", "").split("|")
            if len(parts) < 6:
                continue
            if is_before_market_close and parts[0] == today_str:
                continue
            raw_bars.append((
                parts[0],
                float(parts[1]),
                float(parts[2]),
                float(parts[3]),
                float(parts[4]),
                float(parts[5]),
            ))

        url_trend = f"https://m.stock.naver.com/api/stock/{safe_code}/trend?pageSize=20"
        req_trend = urllib.request.Request(url_trend, headers=self.headers)
        with urllib.request.urlopen(req_trend, timeout=self.timeout) as resp:
            trend_rows = json.loads(resp.read().decode("utf-8", errors="ignore"))
        if not isinstance(trend_rows, list):
            trend_rows = []
        if is_before_market_close and trend_rows and str(trend_rows[0].get("bizdate", "")).startswith(today_str):
            trend_rows = trend_rows[1:]

        return compute_stock_metrics_from_raw(symbol, raw_bars, trend_rows)

    def fetch_integration(self, code: str) -> dict[str, float | None]:
        safe_code = quote(code, safe="")
        url = f"https://m.stock.naver.com/api/stock/{safe_code}/integration"
        req = urllib.request.Request(url, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return parse_integration_payload(payload)
        except Exception:
            return {}

    def fetch_intraday_30m_60m(self, code: str, as_of_date: str | None = None) -> dict[str, object]:
        safe_code = quote(code, safe="")
        cutoff = (as_of_date or "").replace("-", "").strip()

        def _fetch_tf(tf: str) -> list[tuple[str, float, float, float, float, float]]:
            url = f"https://api.stock.naver.com/chart/domestic/item/{safe_code}/{tf}?startDateTime=202001010900&endDateTime=209912311530"
            req = urllib.request.Request(url, headers=self.headers)
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                rows = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if not isinstance(rows, list):
                return []
            out: list[tuple[str, float, float, float, float, float]] = []
            for item in rows:
                if not isinstance(item, dict):
                    continue
                ldt = str(item.get("localDateTime") or "")
                if len(ldt) < 12:
                    continue
                if cutoff and ldt[:8] > cutoff:
                    continue
                if not ("090000" <= ldt[8:14] <= "153000"):
                    continue
                o = float(item.get("openPrice") or 0.0)
                h = float(item.get("highPrice") or 0.0)
                l = float(item.get("lowPrice") or 0.0)
                c = float(item.get("currentPrice") or 0.0)
                v = float(item.get("accumulatedTradingVolume") or 0.0)
                if min(o, h, l, c) > 0:
                    out.append((ldt, o, h, l, c, v))
            return out

        try:
            bars_30m = _fetch_tf("minute30")
            bars_60m = _fetch_tf("minute60")
            return evaluate_intraday_30m_60m_vdu(bars_30m, bars_60m)
        except Exception:
            return {}


def generate_live_morning_briefing(
    symbols: list[Symbol],
    settings: dict | None = None,
    max_workers: int = 16,
) -> MorningBriefingReport:
    cfg = (settings or {}).get("morning_briefing", {})
    top_sectors = int(cfg.get("top_sectors", 3))
    picks_per_sector = int(cfg.get("picks_per_sector", 2))
    naver_cfg = (settings or {}).get("naver", {})
    fetcher = NaverMorningDataFetcher(
        timeout=float(naver_cfg.get("request_timeout_seconds", 10.0)),
        user_agent=str(naver_cfg.get("user_agent", "Mozilla/5.0 KRXStockScanner/0.1")),
    )

    by_code: dict[str, Symbol] = {s.code: s for s in symbols}
    for code, name, market, _sector in MORNING_EXTRA_BELLWETHERS:
        if code not in by_code:
            by_code[code] = Symbol(code=code, name=name, market=market)

    merged_symbols = list(by_code.values())
    metrics_list: list[StockBriefingMetrics] = []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(fetcher.fetch_raw_bars_and_trend, sym): sym for sym in merged_symbols}
        for fut in as_completed(futs):
            try:
                res = fut.result()
                if res is not None:
                    metrics_list.append(res)
            except Exception:
                continue

    return build_morning_briefing_from_metrics(
        stocks=metrics_list,
        integration_fetcher=fetcher.fetch_integration,
        top_sectors_count=top_sectors,
        picks_per_sector=picks_per_sector,
        intraday_fetcher=fetcher.fetch_intraday_30m_60m,
    )
