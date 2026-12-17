import numpy as np

PERIOD_SECONDS = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600,
                  "2h": 7200, "4h": 14400, "6h": 21600, "12h": 43200, "1d": 86400}


def pct_long(ratio):
    if ratio is None:
        return None
    return ratio / (1 + ratio)


def zscore_last(series):
    arr = np.asarray([x for x in series if x is not None], dtype=float)
    if len(arr) < 2:
        return 0.0
    sd = arr.std(ddof=0)
    if sd == 0:
        return 0.0
    return float((arr[-1] - arr.mean()) / sd)


def rolling_z_last(values, window, n):
    """z-score последних n точек; каждая считается по окну из window точек, заканчивающемуся на ней."""
    out = []
    total = len(values)
    for i in range(total - n, total):
        if i < 1:
            out.append(0.0)
            continue
        out.append(zscore_last(values[max(0, i + 1 - window): i + 1]))
    return out


def aligned_divergence(top_pos, glob):
    g = dict(glob)
    out = []
    for ts, tp in top_pos:
        if ts in g and g[ts]:
            out.append((ts, tp / g[ts]))
    return out


def persistent_extreme(zseries, threshold, periods):
    if len(zseries) < periods or periods < 1:
        return False
    last = zseries[-periods:]
    return all(abs(z) > threshold and (z > 0) == (last[0] > 0) for z in last)


def pct_change(series, lookback):
    if len(series) <= lookback:
        return 0.0
    old = series[-1 - lookback]
    if old == 0:
        return 0.0
    return float(series[-1] / old - 1)


def oi_change(oi_series):
    vals = [x for _, x in oi_series]
    return pct_change(vals, 1)


def rsi(closes, period=14):
    arr = np.asarray(closes, dtype=float)
    if len(arr) <= period:
        return 50.0
    diff = np.diff(arr)
    gains = np.where(diff > 0, diff, 0.0)
    losses = np.where(diff < 0, -diff, 0.0)
    avg_gain = gains[-period:].mean()
    avg_loss = losses[-period:].mean()
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return float(100 - 100 / (1 + rs))


def price_setup(closes):
    value = rsi(closes)
    if value >= 70:
        return {"active": True, "side": "overbought", "rsi": value}
    if value <= 30:
        return {"active": True, "side": "oversold", "rsi": value}
    return {"active": False, "side": "neutral", "rsi": value}
