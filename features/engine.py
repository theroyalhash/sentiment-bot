import numpy as np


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


def aligned_divergence(top_pos, glob):
    g = dict(glob)
    out = []
    for ts, tp in top_pos:
        if ts in g and g[ts]:
            out.append((ts, tp / g[ts]))
    return out


def persistent_extreme(zseries, threshold, periods):
    if len(zseries) < periods:
        return False
    last = zseries[-periods:]
    return all(abs(z) > threshold and (z > 0) == (last[0] > 0) for z in last)


def oi_change(oi_series):
    arr = np.asarray([x for _, x in oi_series], dtype=float)
    if len(arr) < 2 or arr[-2] == 0:
        return 0.0
    return float((arr[-1] - arr[-2]) / arr[-2])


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
