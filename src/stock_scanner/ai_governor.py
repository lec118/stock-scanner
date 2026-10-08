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
from stock_scanner.universe import load_stock_sectors

KST = timezone(timedelta(hours=9), name="KST")
DEFAULT_MODEL = os.getenv("OPENAI_REGIME_MODEL", "gpt-4o")
PAID_API_OPT_IN = "STOCK_SCANNER_PAID_API"
MAX_STATE_AGE_MS = 24 * 60 * 60 * 1000  # Covers the following US close (06:30 KST)
DEFAULT_STATE_REL_PATH = "state/regime_state.json"
NAVER_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://m.stock.naver.com/"}
SMA200_WINDOW = 200
MIN_SECTOR_MEMBERS = 5  # ignore micro-themes when ranking industries
LEADING_SECTOR_COUNT = 3
FX_STRESS_KRW = 1400.0  # USD/KRW at or above this is a risk-off signal
SECULAR_LABELS = {
    "SECULAR_BULL": "대세 상승 🟢",
    "RANGE_BOUND": "대세 횡보/차별화 🟡",
    "SECULAR_BEAR": "대세 하락 🔴",
}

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


def _get_json(url: str, timeout: float = 10) -> Any:
    """GET a Naver mobile JSON endpoint (shared headers / decoding)."""
    req = urllib.request.Request(url, headers=NAVER_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_us_index_basic(reuters_code: str) -> dict[str, Any] | None:
    """Fetch current price and change ratio for US index (.INX, .IXIC)."""
    try:
        data = _get_json(f"https://api.stock.naver.com/index/{reuters_code}/basic")
        return {
            "name": data.get("indexName", reuters_code),
            "price": float(data.get("closePriceRaw", 0.0) or 0.0),
            "change_ratio": float(data.get("fluctuationsRatioRaw", 0.0) or 0.0),
        }
    except Exception as exc:
        print(f"[AI Governor] Warning: failed to fetch US index {reuters_code}: {exc}")
        return None


def fetch_us_index_sma200(reuters_code: str) -> float | None:
    """200-day SMA of a US index from Naver's paged history; None if unavailable.

    Kept separate from the quote fetch so a history failure never discards the price.
    """
    closes: list[float] = []
    try:
        for page in range(1, math.ceil(SMA200_WINDOW / 60) + 1):
            items = _get_json(
                f"https://api.stock.naver.com/index/{reuters_code}/price?page={page}&pageSize=60",
                timeout=4,
            )
            if not items:
                break
            closes.extend(float(str(item["closePrice"]).replace(",", "")) for item in items)
    except Exception as exc:
        print(f"[AI Governor] Warning: failed to fetch {reuters_code} history: {exc}")
        return None
    if len(closes) < SMA200_WINDOW:
        return None
    return round(sum(closes[:SMA200_WINDOW]) / SMA200_WINDOW, 2)  # newest first


def fetch_usdkrw_exchange() -> dict[str, Any] | None:
    """Fetch USD/KRW exchange rate from Naver FX API."""
    try:
        data = _get_json("https://api.stock.naver.com/marketindex/exchange/FX_USDKRW")
        info = data.get("exchangeInfo", {})
        return {
            "rate": float(str(info.get("closePrice", "0")).replace(",", "")),
            "change_ratio": float(info.get("fluctuationsRatio", 0.0) or 0.0),
        }
    except Exception as exc:
        print(f"[AI Governor] Warning: failed to fetch USDKRW exchange: {exc}")
        return None


def fetch_top_sectors(universe_sectors: set[str] | None = None) -> list[dict[str, Any]]:
    """Top industries by today's change, best first.

    Micro-themes are dropped, and when ``universe_sectors`` is given only industries
    that actually contain scanned stocks are ranked (a badge for any other is unreachable).
    """
    try:
        groups = _get_json("https://m.stock.naver.com/api/stocks/industry").get("groups", [])
    except Exception as exc:
        print(f"[AI Governor] Warning: failed to fetch top sectors: {exc}")
        return []
    sectors: list[dict[str, Any]] = []
    for group in groups:
        name = str(group.get("name", "")).strip()
        try:
            members = int(group.get("totalCount", 0))
            ratio = float(group.get("changeRate", 0.0))
        except (TypeError, ValueError):
            continue
        if not name or members < MIN_SECTOR_MEMBERS:
            continue
        if universe_sectors is not None and name not in universe_sectors:
            continue
        sectors.append({"sector": name, "change_ratio": ratio})
    sectors.sort(key=lambda s: s["change_ratio"], reverse=True)
    return sectors[:5]


def _index_snapshot(series: list[tuple[date, float]]) -> dict[str, Any]:
    """Price, daily change and 20/60/200-day SMA position for one index."""
    closes = [close for _, close in series]
    current = closes[-1] if closes else 0.0
    prev = closes[-2] if len(closes) >= 2 else current

    def sma(window: int, default: float | None) -> float | None:
        return round(sum(closes[-window:]) / window, 2) if len(closes) >= window else default

    sma20, sma60, sma200 = sma(20, current), sma(60, current), sma(SMA200_WINDOW, None)
    return {
        "price": current,
        "change_pct": round((current - prev) / prev * 100, 2) if prev > 0 else 0.0,
        "sma20": sma20,
        "sma60": sma60,
        "sma200": sma200,
        "above_sma20": current >= sma20,
        "above_sma60": current >= sma60,
        # None (not True) when history is too short: missing data must not read as bullish.
        "above_sma200": None if sma200 is None else current >= sma200,
    }


def collect_macro_metrics(now_dt: datetime | None = None) -> dict[str, Any]:
    """Collect comprehensive macro metrics for KRX & US markets."""
    now_dt = now_dt or datetime.now(KST)
    # The 08:50 briefing must never classify an unfinished current-day bar.
    # A late service restart may run after the market close, when it is valid.
    complete_today = now_dt.hour >= 16

    def completed(rows: list[tuple[date, float]]) -> list[tuple[date, float]]:
        return [row for row in rows if row[0] < now_dt.date()
                or (complete_today and row[0] == now_dt.date())]

    kospi_bars = completed(fetch_krx_index_daily("KOSPI"))
    kosdaq_bars = completed(fetch_krx_index_daily("KOSDAQ"))
    sp500 = fetch_us_index_basic(".INX") or {"name": "S&P 500", "price": 0.0, "change_ratio": 0.0}
    sp500["sma200"] = fetch_us_index_sma200(".INX") if sp500["price"] > 0 else None
    sp500["above_sma200"] = None if sp500["sma200"] is None else sp500["price"] >= sp500["sma200"]
    latest_allowed = now_dt.date() - timedelta(days=7)
    index_data_valid = all(
        len(bars) >= 60 and bars[-1][0] >= latest_allowed
        and all(math.isfinite(close) and close > 0 for _, close in bars[-60:])
        for bars in (kospi_bars, kosdaq_bars)
    )

    return {
        "index_data_valid": index_data_valid,
        "timestamp": now_dt.strftime("%Y-%m-%d %H:%M:%S KST"),
        "date": now_dt.strftime("%Y-%m-%d"),
        "kospi": _index_snapshot(kospi_bars),
        "kosdaq": _index_snapshot(kosdaq_bars),
        "usdkrw": fetch_usdkrw_exchange() or {"rate": 0.0, "change_ratio": 0.0},
        "sp500": sp500,
        "nasdaq": fetch_us_index_basic(".IXIC") or {"name": "NASDAQ", "price": 0.0, "change_ratio": 0.0},
        "leading_sectors": fetch_top_sectors(set(load_stock_sectors().values())),
    }


def classify_secular_trend(
    kospi_above_200: bool | None, sp500_above_200: bool | None, usdkrw_rate: float,
) -> str:
    """Tier-1 macro cycle. ``None`` (missing data) can confirm neither a bull nor a bear."""
    fx_stress = usdkrw_rate >= FX_STRESS_KRW
    if kospi_above_200 is True and sp500_above_200 is True and not fx_stress:
        return "SECULAR_BULL"
    if kospi_above_200 is False and (sp500_above_200 is False or fx_stress):
        return "SECULAR_BEAR"
    return "RANGE_BOUND"


def _regime_context(metrics: dict[str, Any]) -> dict[str, Any]:
    """Macro cycle and leading-sector names persisted with the regime state."""
    trend = classify_secular_trend(
        metrics.get("kospi", {}).get("above_sma200"),
        metrics.get("sp500", {}).get("above_sma200"),
        metrics.get("usdkrw", {}).get("rate", 0.0),
    )
    return {
        "secular_macro": {"trend": trend, "label": SECULAR_LABELS[trend]},
        "leading_sector_names": [
            s["sector"] for s in metrics.get("leading_sectors", [])[:LEADING_SECTOR_COUNT]
        ],
    }


def _ma200_text(index: dict[str, Any]) -> str:
    above = index.get("above_sma200")
    if above is None:
        return "200일선 데이터 부족"
    return f"200일선 {index['sma200']:,.1f}pt {'상회 🟢' if above else '하회 🔴'}"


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

    # Tier 2: short-term tactical regime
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

    context = _regime_context(metrics)
    sectors_summary = ", ".join(
        f"{html.escape(str(s['sector']))}({s['change_ratio']:+.1f}%)"
        for s in metrics.get("leading_sectors", [])[:LEADING_SECTOR_COUNT]
    )
    briefing = (
        f"<b>[🌐 매크로 거시 대세: {context['secular_macro']['label']}]</b>\n"
        f"• 코스피: {kospi.get('price', 0):,.2f}pt / {_ma200_text(kospi)}\n"
        f"• S&P 500: {sp500.get('price', 0):,.2f}pt / {_ma200_text(sp500)}\n"
        f"• 원/달러: {usdkrw.get('rate', 0):,.1f}원 | 나스닥: {nasdaq.get('price', 0):,.2f}pt ({nasdaq.get('change_ratio', 0):+.2f}%)\n\n"
        f"<b>[📊 오늘의 시장 국면: {regime} {'🟢' if regime == 'BULL' else '🟡' if regime == 'CHOP' else '🔴'}]</b>\n"
        f"• 코스피: {kospi.get('price', 0):,.2f}pt ({kospi.get('change_pct', 0):+.2f}%) / 20일선 {kospi.get('sma20', 0):,.2f}pt\n"
        f"• 코스닥: {kosdaq.get('price', 0):,.2f}pt ({kosdaq.get('change_pct', 0):+.2f}%)\n"
        f"• 🔥 주도 섹터 Top {LEADING_SECTOR_COUNT}: {sectors_summary or '집계 중'}\n\n"
        f"<b>[🛡️ 퀀트 대응 가이드]</b>\n"
        f"{guide}\n"
        f"• 신규 진입: {'허용' if allow_entries else '🚫 전면 차단 (현금 보존)'}\n"
        f"• 추천 등급: {'S등급만 엄선' if only_s_grade else 'A/S등급 전체 탐색'}"
    )

    return {
        "timestamp": metrics.get("timestamp"),
        "regime": regime,
        **context,
        "market_summary": f"Macro: {context['secular_macro']['trend']} | Tactical: {regime} (KOSPI 20MA={kospi_above_20})",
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
            parsed.update(_regime_context(metrics))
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
