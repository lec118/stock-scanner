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
Candidate alerts show a chase ceiling, not an executable order. To prevent FOMO
and excessive chase after extended candles, the signal candle's close must not
exceed the prior high by more than `maximum_extension_pct` (default: 3.0%).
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
