# Daily #4 EMA50/SMA20 re-ignition watch

The recommendation-only scanner runs after 09:05 KST for KRX and 06:30 KST
for US stocks. It evaluates only the previous completed daily candle.
#2 remains the JUSTEM-style pullback;
#4 separately looks for an elevated trend, a real EMA50- or SMA20-area reset, 4–18
quiet trading sessions holding support, then a strong bullish daily reclaim
with renewed turnover near its recent high. The reference line actually used
for the reset is recorded and shown in the alert. This reflects the live bot's
ZETA/RENDER-style #4 structure, but uses daily-specific thresholds. The two
strategies use one alert per symbol/day: #4 wins
only when it is S-grade and #2 is not; otherwise #2 wins.

The #4 invalidation reference is below the confirmed re-ignition candle's low
with an ATR buffer, matching the live bot's structural stop concept. This is
an informational level, not a stop order.

The daily-specific Option 1 filters currently configured are:
1. **SMA20 extension (`max_candle_sma20_gap_pct`)**: The daily close may be at most 10% above SMA20 for KRX, or 12% for US stocks.
2. **Consecutive alignment (`min_consec_bull_bars`)**: Currently `0` (disabled). Increasing it requires consecutive completed days with EMA9 >= SMA20.
3. **Signal-day change (`min_signal_change_pct`, `max_signal_change_pct`)**: Previous close to signal close must be 2–12% for KRX, or 2–14% for US stocks.
4. **Turnover dry-down (`max_vol_dry_ratio`)**: Recent base turnover may be at most 75% of the observed pre-reset peak.

Candidate alerts show a chase ceiling, not an executable order. To prevent FOMO
and excessive chase after extended candles, the signal candle's close must not
exceed the prior high by more than `maximum_extension_pct` (3.5% for KRX, 8% for US).
Any candidate closing above `prior_high * (1 + maximum_extension_pct)` is strictly
rejected. Furthermore, `chase_limit` is bounded by this extension cap ceiling.
If the current day's open appears in the daily feed, the alert labels a gap above
the ceiling or below invalidation. When it is absent, the gap is explicitly unverified.
The current price must always be checked independently; the daily feed is not
a live quote and the scanner never places orders.

The values in `config/settings.toml` are configurable starting hypotheses, not
the futures strategy's hourly thresholds and not a profitability claim.
Unit tests use synthetic bars and make no network calls. Historical returns,
next-day execution, fees and slippage have not been validated for #4.
