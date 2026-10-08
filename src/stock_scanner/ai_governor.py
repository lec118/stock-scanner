"""AI Market Regime Governor for Stock Scanner.

Collects public stock-market indicators and evaluates BULL/CHOP/BEAR with
deterministic rules. A paid OpenAI API call requires explicit operator opt-in.
Regime state is written atomically and used only while valid and fresh.
"""
from __future__ import annotations

import html
import json
import math
import os
import re
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from stock_scanner.config import env, load_env_file
from stock_scanner.telegram import TelegramSender

KST = timezone(timedelta(hours=9), name="KST")
DEFAULT_MODEL = os.getenv("OPENAI_REGIME_MODEL", "gpt-4o")
PAID_API_OPT_IN = "STOCK_SCANNER_PAID_API"
MAX_STATE_AGE_MS = 24 * 60 * 60 * 1000  # Covers the following US close (06:30 KST)
DEFAULT_STATE_REL_PATH = "state/regime_state.json"

BASELINE_PARAMS: dict[str, Any] = {
    "allow_new_entries": True,
    "only_s_grade_in_chop": False,
    "min_vol_ratio": 1.8,
    "max_comp_atr": 3.5,
    "trend_min_rr": 1.5,
}


def _unavailable(reason: str) -> dict[str, Any]:
    return {
        "regime": "UNKNOWN",
        "control_enabled": False,
        "status": reason,
        "dynamic_params": dict(BASELINE_PARAMS),
        "timestamp": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST"),
    }


def _atomic_write_json(file_path: Path, data: dict[str, Any]) -> None:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile("w", dir=file_path.parent, delete=False, encoding="utf-8")
    try:
        json.dump(data, temp, ensure_ascii=False, indent=2)
        temp.flush()
        os.fsync(temp.fileno())
        temp.close()
        os.replace(temp.name, file_path)
    except Exception:
        if os.path.exists(temp.name):
            os.remove(temp.name)
        raise


def _claim_daily_briefing(project_root: Path, day: date) -> bool:
    """Claim one Telegram attempt per KST day across processes and restarts.

    Telegram has no idempotency key. Keep the claim even if delivery times out:
    the server may have accepted that request, so automatic retry could duplicate it.
    """
    claim = project_root / "state" / f"ai_briefing_{day.isoformat()}.claim"
    claim.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(datetime.now(KST).isoformat() + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return True


def _previous_briefing_today(state_path: Path, day: date) -> bool:
    """Avoid a repeat when upgrading an already-running pre-claim release."""
    try:
        previous = json.loads(state_path.read_text(encoding="utf-8"))
        if previous.get("briefing_claim_version") == 1:
            return False  # New releases use the durable daily claim instead.
        generated = previous.get("generated_at_ms")
        if type(generated) is not int or not previous.get("telegram_briefing"):
            return False
        local = datetime.fromtimestamp(generated / 1000, KST)
        return local.date() == day and (local.hour, local.minute) >= (8, 50)
    except (OSError, ValueError, TypeError, OverflowError):
        return False


def fetch_krx_index_daily(symbol: str, count: int = 260) -> list[tuple[date, float]]:
    """Fetch recent daily close prices for KOSPI / KOSDAQ via Naver chart endpoint."""
    url = f"https://fchart.stock.naver.com/sise.nhn?symbol={symbol}&timeframe=day&count={count}&requestType=0"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            root = ET.fromstring(resp.read().decode("euc-kr"))
            res: list[tuple[date, float]] = []
            for item in root.findall(".//item"):
                parts = item.attrib["data"].split("|")
                dt = datetime.strptime(parts[0], "%Y%m%d").date()
                res.append((dt, float(parts[4])))
            return res
    except Exception as exc:
        print(f"[AI Governor] Warning: failed to fetch KRX index {symbol}: {exc}")
        return []


def fetch_us_index_basic(reuters_code: str, fetch_sma200: bool = False) -> dict[str, Any] | None:
    """Fetch current price and change ratio for US index (.INX, .IXIC), optionally computing 200-SMA."""
    url = f"https://api.stock.naver.com/index/{reuters_code}/basic"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://m.stock.naver.com/"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            curr = float(data.get("closePriceRaw", 0.0) or 0.0)
            result: dict[str, Any] = {
                "name": data.get("indexName", reuters_code),
                "price": curr,
                "change_ratio": float(data.get("fluctuationsRatioRaw", 0.0) or 0.0),
                "sma200": 0.0,
                "above_sma200": True,
            }
            if fetch_sma200 and curr > 0:
                closes: list[float] = []
                for p in range(1, 5):
                    p_url = f"https://api.stock.naver.com/index/{reuters_code}/price?page={p}&pageSize=60"
                    p_req = urllib.request.Request(
                        p_url,
                        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://m.stock.naver.com/"},
                    )
                    with urllib.request.urlopen(p_req, timeout=4) as p_resp:
                        items = json.loads(p_resp.read().decode("utf-8"))
                        if not items:
                            break
                        closes.extend([
                            float(str(x.get("closePrice", "0")).replace(",", ""))
                            for x in items if "closePrice" in x
                        ])
                if len(closes) >= 180:
                    cnt = min(len(closes), 200)
                    sma200 = round(sum(closes[:cnt]) / cnt, 2)
                    result["sma200"] = sma200
                    result["above_sma200"] = curr >= sma200
            return result
    except Exception as exc:
        print(f"[AI Governor] Warning: failed to fetch US index {reuters_code}: {exc}")
        return None


def fetch_usdkrw_exchange() -> dict[str, Any] | None:
    """Fetch USD/KRW exchange rate from Naver FX API."""
    url = "https://api.stock.naver.com/marketindex/exchange/FX_USDKRW"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://m.stock.naver.com/"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            info = data.get("exchangeInfo", {})
            close_str = str(info.get("closePrice", "0")).replace(",", "")
            return {
                "rate": float(close_str),
                "change_ratio": float(info.get("fluctuationsRatio", 0.0) or 0.0),
            }
    except Exception as exc:
        print(f"[AI Governor] Warning: failed to fetch USDKRW exchange: {exc}")
        return None


def fetch_top_sectors() -> list[dict[str, Any]]:
    """Fetch top leading industry sectors from Naver Finance JSON API."""
    url = "https://m.stock.naver.com/api/stocks/industry"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://m.stock.naver.com/"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            groups = data.get("groups", [])
            sectors: list[dict[str, Any]] = []
            for g in groups:
                total_cnt = int(g.get("totalCount", 0))
                # Filter out single-stock or micro-themes (< 5 stocks) to isolate authentic leading industries
                if total_cnt < 5:
                    continue
                try:
                    ratio = float(g.get("changeRate", 0.0))
                except (ValueError, TypeError):
                    ratio = 0.0
                name = str(g.get("name", "")).strip()
                if not name:
                    continue
                sectors.append({
                    "sector": name,
                    "change_ratio": ratio,
                    "total_count": total_cnt,
                    "rise_count": int(g.get("riseCount", 0)),
                    "fall_count": int(g.get("fallCount", 0)),
                })
            sectors.sort(key=lambda s: s["change_ratio"], reverse=True)
            return sectors[:8]
    except Exception as exc:
        print(f"[AI Governor] Warning: failed to fetch top sectors: {exc}")
        return []


def collect_macro_metrics(now_dt: datetime | None = None) -> dict[str, Any]:
    """Collect comprehensive macro metrics for KRX & US markets."""
    now_dt = now_dt or datetime.now(KST)
    # The 08:50 briefing must never classify an unfinished current-day bar.
    # A late service restart may run after the market close, when it is valid.
    complete_today = now_dt.hour >= 16
    def completed(rows: list[tuple[date, float]]) -> list[tuple[date, float]]:
        return [row for row in rows if row[0] < now_dt.date()
                or (complete_today and row[0] == now_dt.date())]

    kospi_bars = completed(fetch_krx_index_daily("KOSPI", count=260))
    kosdaq_bars = completed(fetch_krx_index_daily("KOSDAQ", count=260))
    usdkrw = fetch_usdkrw_exchange()
    sp500 = fetch_us_index_basic(".INX", fetch_sma200=True)
    nasdaq = fetch_us_index_basic(".IXIC")
    sectors = fetch_top_sectors()

    def calc_mas(series: list[tuple[date, float]]) -> tuple[float, float, float, float, float]:
        if not series:
            return 0.0, 0.0, 0.0, 0.0, 0.0
        closes = [c for _, c in series]
        current = closes[-1]
        prev = closes[-2] if len(closes) >= 2 else current
        change_pct = round((current - prev) / prev * 100, 2) if prev > 0 else 0.0
        sma20 = round(sum(closes[-20:]) / 20.0, 2) if len(closes) >= 20 else current
        sma60 = round(sum(closes[-60:]) / 60.0, 2) if len(closes) >= 60 else current
        sma200 = round(sum(closes[-200:]) / 200.0, 2) if len(closes) >= 200 else current
        return current, change_pct, sma20, sma60, sma200

    kospi_curr, kospi_chg, kospi_sma20, kospi_sma60, kospi_sma200 = calc_mas(kospi_bars)
    kosdaq_curr, kosdaq_chg, kosdaq_sma20, kosdaq_sma60, kosdaq_sma200 = calc_mas(kosdaq_bars)
    latest_allowed = now_dt.date() - timedelta(days=7)
    index_data_valid = all(
        len(bars) >= 60 and bars[-1][0] >= latest_allowed
        and all(math.isfinite(close) and close > 0 for _, close in bars[-60:])
        for bars in (kospi_bars, kosdaq_bars)
    )

    kospi_above_200 = kospi_curr >= kospi_sma200 if kospi_sma200 > 0 else True
    sp500_info = sp500 or {"name": "S&P 500", "price": 0.0, "change_ratio": 0.0, "sma200": 0.0, "above_sma200": True}
    sp500_above_200 = sp500_info.get("above_sma200", True)
    rate = usdkrw.get("rate", 0.0) if usdkrw else 0.0

    if kospi_above_200 and sp500_above_200 and (rate < 1420.0 or rate == 0.0):
        secular_trend = "SECULAR_BULL"
        secular_label = "대세 상승 🟢"
        secular_guide = "한·미 주요 지수가 200일선 상단에 위치하는 장기 대세 상승 사이클입니다. 단기 조정 시 주도 섹터 눌림목(#2) 및 수축돌파(#4) 탐색이 유리합니다."
    elif (not kospi_above_200 and not sp500_above_200) or (not kospi_above_200 and rate >= 1400.0):
        secular_trend = "SECULAR_BEAR"
        secular_label = "대세 하락 🔴"
        secular_guide = "200일선 이탈 및 환율 급등으로 장기 역추세 국면입니다. 장기 보유를 지양하고 현금 보존과 철저한 손절선 준수가 필요합니다."
    else:
        secular_trend = "RANGE_BOUND"
        secular_label = "대세 횡보/차별화 🟡"
        secular_guide = "200일선 공방 및 시장 간 차별화 국면입니다. 지수 전반의 동반 상승보다는 수급이 집중되는 주도 섹터 중심의 선별 대응이 필요합니다."

    return {
        "index_data_valid": index_data_valid,
        "timestamp": now_dt.strftime("%Y-%m-%d %H:%M:%S KST"),
        "date": now_dt.strftime("%Y-%m-%d"),
        "secular_macro": {
            "trend": secular_trend,
            "label": secular_label,
            "guide": secular_guide,
            "kospi_above_200": kospi_above_200,
            "sp500_above_200": sp500_above_200,
        },
        "kospi": {
            "price": kospi_curr,
            "change_pct": kospi_chg,
            "sma20": kospi_sma20,
            "sma60": kospi_sma60,
            "sma200": kospi_sma200,
            "above_sma20": kospi_curr >= kospi_sma20 if kospi_sma20 else True,
            "above_sma60": kospi_curr >= kospi_sma60 if kospi_sma60 else True,
            "above_sma200": kospi_above_200,
        },
        "kosdaq": {
            "price": kosdaq_curr,
            "change_pct": kosdaq_chg,
            "sma20": kosdaq_sma20,
            "sma60": kosdaq_sma60,
            "sma200": kosdaq_sma200,
            "above_sma20": kosdaq_curr >= kosdaq_sma20 if kosdaq_sma20 else True,
            "above_sma60": kosdaq_curr >= kosdaq_sma60 if kosdaq_sma60 else True,
            "above_sma200": kosdaq_curr >= kosdaq_sma200 if kosdaq_sma200 else True,
        },
        "usdkrw": usdkrw or {"rate": 0.0, "change_ratio": 0.0},
        "sp500": sp500_info,
        "nasdaq": nasdaq or {"name": "NASDAQ", "price": 0.0, "change_ratio": 0.0},
        "leading_sectors": sectors[:5],
        "leading_sector_names": [s["sector"] for s in sectors[:5]],
    }


def fallback_rule_evaluation(metrics: dict[str, Any]) -> dict[str, Any]:
    """100% Deterministic rule-based regime evaluator if OpenAI is disabled or fails."""
    if metrics.get("index_data_valid") is False:
        return _unavailable("INSUFFICIENT_KRX_INDEX_DATA")
    kospi = metrics.get("kospi", {})
    kosdaq = metrics.get("kosdaq", {})
    usdkrw = metrics.get("usdkrw", {})
    nasdaq = metrics.get("nasdaq", {})
    sp500 = metrics.get("sp500", {})

    kospi_above_20 = kospi.get("above_sma20", True)
    kospi_above_60 = kospi.get("above_sma60", True)
    kosdaq_above_20 = kosdaq.get("above_sma20", True)
    nasdaq_chg = nasdaq.get("change_ratio", 0.0)

    # Classification logic (Tier 2: Short-term tactical regime)
    nasdaq_stable = nasdaq.get("price", 0.0) > 0 and nasdaq_chg > -1.0
    if (kospi_above_20 and kospi_above_60) and (kosdaq_above_20 or nasdaq_stable):
        regime = "BULL"
        allow_entries = True
        only_s_grade = False
        min_vol = 1.8
        comp_atr = 3.5
        trend_min_rr = 1.5
        guide = "지수 정배열 및 모멘텀 지속. 주도 섹터 눌림목(#2) 및 돌파(#4) 적극 탐색."
    elif (not kospi_above_20 and not kospi_above_60) or (kospi.get("change_pct", 0) < -1.5 and nasdaq_chg < -1.5):
        regime = "BEAR"
        allow_entries = False
        only_s_grade = True
        min_vol = 2.2
        comp_atr = 2.5
        trend_min_rr = 2.0
        guide = "지수 20일선 및 60일선 하향 이탈로 약세 국면. 신규 매수 추천 차단 및 100% 현금 보존 권고."
    else:
        regime = "CHOP"
        allow_entries = True
        only_s_grade = True
        min_vol = 2.0
        comp_atr = 2.8
        trend_min_rr = 1.8
        guide = "박스권 혼조세 국면. 휩소 방지를 위해 거래량 폭발 S등급 주도주만 선별 추천."

    # Tier 1: Secular Macro Trend
    secular = metrics.get("secular_macro", {})
    secular_trend = secular.get("trend")
    if not secular_trend:
        kospi_200 = kospi.get("above_sma200", kospi_above_60)
        sp_200 = sp500.get("above_sma200", True)
        rate = usdkrw.get("rate", 0.0)
        if kospi_200 and sp_200 and (rate < 1420.0 or rate == 0.0):
            secular_trend = "SECULAR_BULL"
            secular_label = "대세 상승 🟢"
        elif not kospi_200 and (not sp_200 or rate >= 1400.0):
            secular_trend = "SECULAR_BEAR"
            secular_label = "대세 하락 🔴"
        else:
            secular_trend = "RANGE_BOUND"
            secular_label = "대세 횡보/차별화 🟡"
    else:
        secular_label = secular.get("label", secular_trend)

    leading_sectors = metrics.get("leading_sectors", [])
    sectors_summary = ", ".join(
        f"{html.escape(str(s['sector']))}({s['change_ratio']:+.1f}%)"
        for s in leading_sectors[:3]
    )

    kospi_sma200_val = kospi.get("sma200")
    sp500_sma200_val = sp500.get("sma200")
    kospi_200_str = f" / 200일선 {kospi_sma200_val:,.1f}pt" if kospi_sma200_val else ""
    sp500_200_str = f" / 200일선 {sp500_sma200_val:,.1f}pt" if sp500_sma200_val else ""

    briefing = (
        f"<b>[🌐 매크로 거시 대세: {secular_label}]</b>\n"
        f"• 코스피: {kospi.get('price', 0):,.2f}pt{kospi_200_str} ({'200일선 상회 🟢' if kospi.get('above_sma200', True) else '200일선 하회 🔴'})\n"
        f"• S&P 500: {sp500.get('price', 0):,.2f}pt{sp500_200_str} ({'200일선 상회 🟢' if sp500.get('above_sma200', True) else '200일선 하회 🔴'})\n"
        f"• 원/달러: {usdkrw.get('rate', 0):,.1f}원 | 나스닥: {nasdaq.get('price', 0):,.2f}pt ({nasdaq.get('change_ratio', 0):+.2f}%)\n\n"
        f"<b>[📊 오늘의 시장 국면: {regime} {'🟢' if regime == 'BULL' else '🟡' if regime == 'CHOP' else '🔴'}]</b>\n"
        f"• 코스피: {kospi.get('price', 0):,.2f}pt ({kospi.get('change_pct', 0):+.2f}%) / 20일선 {kospi.get('sma20', 0):,.2f}pt\n"
        f"• 코스닥: {kosdaq.get('price', 0):,.2f}pt ({kosdaq.get('change_pct', 0):+.2f}%)\n"
        f"• 🔥 주도 섹터 Top 3: {sectors_summary or '집계 중'}\n\n"
        f"<b>[🛡️ 퀀트 대응 가이드]</b>\n"
        f"{guide}\n"
        f"• 신규 진입: {'허용' if allow_entries else '🚫 전면 차단 (현금 보존)'}\n"
        f"• 추천 등급: {'S등급만 엄선' if only_s_grade else 'A/S등급 전체 탐색'}"
    )

    return {
        "timestamp": metrics.get("timestamp"),
        "regime": regime,
        "secular_macro": {
            "trend": secular_trend,
            "label": secular_label,
            "kospi_above_200": kospi.get("above_sma200", True),
            "sp500_above_200": sp500.get("above_sma200", True),
        },
        "leading_sectors": leading_sectors,
        "leading_sector_names": [s["sector"] for s in leading_sectors if isinstance(s, dict) and "sector" in s],
        "market_summary": f"Macro: {secular_trend} | Tactical: {regime} (KOSPI 20MA={kospi_above_20})",
        "telegram_briefing": briefing,
        "dynamic_params": {
            "allow_new_entries": allow_entries,
            "only_s_grade_in_chop": only_s_grade,
            "min_vol_ratio": min_vol,
            "max_comp_atr": comp_atr,
            "trend_min_rr": trend_min_rr,
        },
    }


def evaluate_with_openai(metrics: dict[str, Any], model_name: str = DEFAULT_MODEL) -> dict[str, Any] | None:
    """Evaluate market regime using OpenAI API (gpt-4o / gpt-4o-mini) via standard urllib."""
    if os.getenv(PAID_API_OPT_IN) != "1":
        return None
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return None

    system_prompt = (
        "You are the Chief Risk Officer (CRO) of a quantitative stock hedge fund. "
        "Analyze macro stock metrics (KOSPI, KOSDAQ, USDKRW, US S&P500/NASDAQ, leading sectors) "
        "and determine the market regime for today: BULL, CHOP, or BEAR. "
        "Output strict JSON only without markdown code fences."
    )

    sectors_text = ", ".join(f"{s['sector']} ({s['change_ratio']:+.2f}%)" for s in metrics.get("leading_sectors", []))
    user_prompt = f"""
[Macro Market Indicators - {metrics['timestamp']}]
- KOSPI: {metrics['kospi']['price']:,.2f} ({metrics['kospi']['change_pct']:+.2f}%), 20-SMA: {metrics['kospi']['sma20']:,.2f}, 60-SMA: {metrics['kospi']['sma60']:,.2f}
- KOSDAQ: {metrics['kosdaq']['price']:,.2f} ({metrics['kosdaq']['change_pct']:+.2f}%), 20-SMA: {metrics['kosdaq']['sma20']:,.2f}
- USD/KRW Exchange Rate: {metrics['usdkrw']['rate']:,.1f} KRW ({metrics['usdkrw']['change_ratio']:+.2f}%)
- S&P 500: {metrics['sp500']['price']:,.2f} ({metrics['sp500']['change_ratio']:+.2f}%)
- NASDAQ: {metrics['nasdaq']['price']:,.2f} ({metrics['nasdaq']['change_ratio']:+.2f}%)
- Top Leading Sectors: {sectors_text}

[Regime Guidelines]
1. BULL: KOSPI/KOSDAQ above 20MA & 60MA, healthy volume, foreign market stable.
   -> allow_new_entries=true, only_s_grade_in_chop=false, min_vol_ratio=1.8, trend_min_rr=1.5
2. CHOP: Mixed signals, range-bound, or 20MA test.
   -> allow_new_entries=true, only_s_grade_in_chop=true, min_vol_ratio=2.0, trend_min_rr=1.8
3. BEAR: Major index breaking below 20MA/60MA, surging exchange rate, heavy selloff.
   -> allow_new_entries=false, only_s_grade_in_chop=true, min_vol_ratio=2.2, trend_min_rr=2.0

Return JSON format:
{{
  "regime": "BULL" | "CHOP" | "BEAR",
  "market_summary": "1-2 sentence English summary",
  "telegram_briefing": "Concise 3-paragraph Korean HTML message with emojis. Include market overview, top sector mention, and action guide.",
  "dynamic_params": {{
    "allow_new_entries": boolean,
    "only_s_grade_in_chop": boolean,
    "min_vol_ratio": float,
    "max_comp_atr": float,
    "trend_min_rr": float
  }}
}}
"""

    payload = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
    }

    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
            content = raw["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            parsed["timestamp"] = metrics["timestamp"]
            parsed["model_used"] = model_name
            parsed["secular_macro"] = metrics.get("secular_macro")
            parsed["leading_sectors"] = metrics.get("leading_sectors", [])
            parsed["leading_sector_names"] = metrics.get("leading_sector_names", [])
            # Format telegram briefing tags safely
            briefing = parsed.get("telegram_briefing", "")
            briefing = re.sub(r"<br\s*/?>", "\n", briefing, flags=re.IGNORECASE)
            briefing = re.sub(r"</?p\s*>", "\n", briefing, flags=re.IGNORECASE)
            parsed["telegram_briefing"] = briefing.strip()
            return parsed
    except Exception as exc:
        print(f"[AI Governor] OpenAI API call failed ({type(exc).__name__}). Falling back to rules.")
        return None


def validate_regime_state(payload: Any, now_ms: int) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("regime") not in {"BULL", "CHOP", "BEAR"}:
        raise ValueError("Invalid regime")
    if payload.get("control_enabled", True) is not True:
        raise ValueError("Disabled regime state")
    created = payload.get("generated_at_ms")
    if type(created) is not int or not 0 <= now_ms - created <= MAX_STATE_AGE_MS:
        raise ValueError("Stale or future-dated regime state")

    params = payload.get("dynamic_params", {})
    if not isinstance(params, dict) or type(params.get("allow_new_entries")) is not bool:
        raise ValueError("Invalid dynamic params")
    if payload["regime"] == "BEAR" and params["allow_new_entries"]:
        raise ValueError("Bear regime cannot enable new entries")
    if type(params.get("only_s_grade_in_chop")) is not bool:
        raise ValueError("Invalid grade control")
    for name, lower, upper in (
        ("min_vol_ratio", 1.0, 3.0),
        ("max_comp_atr", 1.0, 5.0),
        ("trend_min_rr", 0.5, 3.0),
    ):
        value = params.get(name)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or not lower <= value <= upper):
            raise ValueError(f"Invalid {name}")

    return {
        **payload,
        "control_enabled": True,
        "generated_at_ms": created,
    }


def run_governor_cycle(
    project_root: Path,
    send_alert: bool = True,
    model_name: str = DEFAULT_MODEL,
) -> dict[str, Any]:
    """Execute a single market regime cycle, update regime_state.json, and send briefing."""
    print(f"\n[AI Governor] Starting market evaluation cycle at {datetime.now(KST).strftime('%H:%M:%S KST')}...")
    load_env_file(project_root / ".env")

    metrics = collect_macro_metrics()
    fallback = fallback_rule_evaluation(metrics)

    decision = fallback
    if fallback["regime"] != "UNKNOWN":
        decision = evaluate_with_openai(metrics, model_name=model_name) or fallback
    generated_at_ms = int(time.time() * 1000)
    decision["generated_at_ms"] = generated_at_ms

    state_path = project_root / DEFAULT_STATE_REL_PATH
    briefing_day = datetime.now(KST).date()
    already_briefed = _previous_briefing_today(state_path, briefing_day)
    if decision["regime"] != "UNKNOWN":
        try:
            decision = validate_regime_state(decision, generated_at_ms)
        except ValueError as exc:
            print(f"[AI Governor] Validation error ({type(exc).__name__}); using fallback rules.")
            fallback["generated_at_ms"] = generated_at_ms
            decision = validate_regime_state(fallback, generated_at_ms)

    decision["briefing_claim_version"] = 1
    _atomic_write_json(state_path, decision)
    print(f"[AI Governor] Regime evaluated: [{decision['regime']}]. Saved to {state_path}")

    if send_alert and decision.get("telegram_briefing"):
        token = env("TELEGRAM_BOT_TOKEN")
        chat_id = env("TELEGRAM_CHAT_ID")
        if token and chat_id:
            if already_briefed:
                _claim_daily_briefing(project_root, briefing_day)
                print("[AI Governor] Prior release already evaluated today's briefing; duplicate suppressed.")
            elif _claim_daily_briefing(project_root, briefing_day):
                sender = TelegramSender(token, chat_id)
                delivery = sender.send(decision["telegram_briefing"])
                print(f"[AI Governor] Morning Telegram briefing: {'SUCCESS' if delivery.ok else 'FAILED/UNCERTAIN (' + delivery.detail + '); no automatic retry'}")
            else:
                print("[AI Governor] Morning Telegram briefing already attempted today; duplicate suppressed.")
        else:
            print("[AI Governor] Telegram not configured in .env. Skipping send.")

    return decision


def load_current_regime_state(project_root: Path) -> dict[str, Any]:
    """Read current regime state safely; falls back to UNKNOWN if stale or missing."""
    state_path = project_root / DEFAULT_STATE_REL_PATH
    if not state_path.exists():
        return _unavailable("MISSING_STATE")
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
            if isinstance(raw, dict) and raw.get("regime") == "UNKNOWN":
                return _unavailable(str(raw.get("status", "UNKNOWN")))
            return validate_regime_state(raw, int(time.time() * 1000))
    except Exception as exc:
        return _unavailable(f"INVALID_OR_STALE ({type(exc).__name__})")
