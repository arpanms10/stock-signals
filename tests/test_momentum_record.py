import datetime as dt

import pandas as pd

from records import momentum_record as mr

D = dt.date


def _px(rows):
    return pd.DataFrame(rows, columns=["date", "close"])


def test_performance_measures_from_price_date_against_index(monkeypatch):
    from data import store
    prices = {
        # Split after the record: the store's adjusted closes make it a gain.
        "AAA": _px([(D(2026, 11, 19), 90), (D(2026, 11, 20), 50), (D(2026, 11, 30), 60)]),
        "BBB": _px([(D(2026, 11, 20), 100), (D(2026, 11, 25), 80), (D(2026, 11, 30), 95)]),
        "CCC": _px([]),
    }
    index = _px([(D(2026, 11, 20), 1000), (D(2026, 11, 30), 1020)])
    monkeypatch.setattr(store, "load_prices", lambda con, s, adjusted=True: prices[s])
    monkeypatch.setattr(store, "load_index", lambda con, s: index)
    month = pd.DataFrame({
        "price_date": [D(2026, 11, 20)] * 3, "benchmark": ["IDX"] * 3,
        "benchmark_close": [1000.0] * 3, "symbol": ["AAA", "BBB", "CCC"],
        "list": ["Both", "9M only", "12M only"], "rank_main": [1, 2, 40],
        "rank_cmp": [1, 30, 3], "price": [100.0, 100.0, 10.0], "sector": ["X"] * 3,
    })
    t, bench = mr.performance(month, con=object())
    by = t.set_index("symbol")
    assert round(bench["ret_pct"], 6) == 2.0
    assert round(by.loc["AAA", "ret_pct"], 6) == 20.0      # 50 -> 60, not 100 -> 60
    assert round(by.loc["AAA", "excess_pct"], 6) == 18.0
    assert round(by.loc["BBB", "worst_pct"], 6) == -20.0
    assert pd.isna(by.loc["CCC", "ret_pct"])               # no prices: no return

    s = mr.summary(t, n_hold=15).set_index("group")
    assert s.loc["All picks", "n"] == 2                    # CCC has no return
    assert s.loc["Main rank top 15 (the strategy's book)", "n"] == 2
    assert s.loc["All picks", "beat_index"] == 50.0


def test_months_empty_when_nothing_recorded(tmp_path):
    assert mr.months(tmp_path / "none.xlsx") == []
    assert mr.recent_symbols(path=tmp_path / "none.xlsx") == set()


def test_status_now_follows_enter_and_exit_ranks():
    s = mr.status_now
    assert s({"rank": 15, "why": "ranked"}) == "Enter / hold"
    assert s({"rank": 16, "why": "ranked"}) == "Hold (no new entry)"
    assert s({"rank": 30, "why": "ranked"}) == "Hold (no new entry)"
    assert s({"rank": 31, "why": "ranked"}) == "Exit: rank past 30"
    assert s({"rank": None, "why": "below_200dma"}) == "Exit: below 200 DMA"
    assert s({"rank": None, "why": "too_little_history"}).startswith("Unranked")
    # Dropping out of the liquid universe is not an exit signal.
    assert s(None) == "Unranked: outside universe"
