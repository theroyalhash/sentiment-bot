from features.engine import pct_long, zscore_last, persistent_extreme, rsi, price_setup


def test_pct_long():
    assert abs(pct_long(1.0) - 0.5) < 1e-9


def test_zscore_constant():
    assert zscore_last([1, 1, 1]) == 0.0


def test_zscore_outlier():
    assert zscore_last([0, 0, 0, 10]) > 1.0


def test_persistent_extreme():
    assert persistent_extreme([2.5, 2.6], 2.0, 2)
    assert not persistent_extreme([2.5, -2.6], 2.0, 2)


def test_price_setup_overbought():
    closes = list(range(1, 40))
    assert price_setup(closes)["side"] == "overbought"
