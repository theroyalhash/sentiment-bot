def directional_return(direction, entry, exit_):
    if entry == 0:
        return 0.0
    raw = (exit_ - entry) / entry
    return raw if direction == "long" else -raw


def horizons_to_seconds(horizons):
    mult = {"h": 3600, "d": 86400}
    out = {}
    for h in horizons:
        unit = h[-1]
        out[h] = int(h[:-1]) * mult[unit]
    return out
