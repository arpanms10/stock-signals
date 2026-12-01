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


def test_recommended_since_counts_the_current_unbroken_run(tmp_path):
    from openpyxl import Workbook
    path = tmp_path / "picks.xlsx"
    wb = Workbook(); wb.remove(wb.active)
    months = [("Sep 2026", "2026-09-01", ["AAA", "BBB"]),
              ("Oct 2026", "2026-10-02", ["AAA"]),
              ("Nov 2026", "2026-11-20", ["AAA", "BBB", "CCC"])]
    for name, day, syms in months:
        ws = wb.create_sheet(name)
        ws.append(["price_date", "symbol"])
        for s in syms:
            ws.append([day, s])
    wb.save(path)
    got = mr.recommended_since(path)
    assert got["AAA"] == {"since": D(2026, 9, 1), "months": 3}
    assert got["BBB"] == {"since": D(2026, 11, 20), "months": 1}   # left in Oct
    assert got["CCC"]["months"] == 1
    assert mr.recommended_since(tmp_path / "none.xlsx") == {}


def test_month_plan_ranks_on_previous_month_end_close():
    nov = ["2026-11-26", "2026-11-27", "2026-11-30"]
    p = mr.month_plan(D(2026, 12, 1), nov)
    assert p["sheet"] == "Dec 2026" and p["upto"] == D(2026, 11, 30) and p["ready"]
    # Mid-month: still the same list, ranked on the same close.
    p15 = mr.month_plan(D(2026, 12, 15), nov + ["2026-12-01", "2026-12-14"])
    assert (p15["sheet"], p15["upto"], p15["ready"]) == ("Dec 2026", D(2026, 11, 30), True)


def test_month_plan_waits_for_the_month_end_close():
    # Prices not refreshed past Friday 27 Nov; Monday 30 Nov is the last weekday.
    p = mr.month_plan(D(2026, 12, 1), ["2026-11-26", "2026-11-27"])
    assert not p["ready"]
    # Month ending on a Saturday: Friday's close is the month-end close.
    p = mr.month_plan(D(2026, 11, 2), ["2026-10-29", "2026-10-30"])
    assert p["sheet"] == "Nov 2026" and p["ready"] and p["upto"] == D(2026, 10, 30)
    # A holiday on the last weekday: ready once this month's first close is in.
    p = mr.month_plan(D(2026, 11, 3), ["2026-10-29", "2026-11-02"])
    assert p["ready"] and p["upto"] == D(2026, 10, 29)


def test_current_list_prefers_this_month_else_latest(tmp_path):
    from openpyxl import Workbook
    path = tmp_path / "picks.xlsx"
    wb = Workbook(); wb.remove(wb.active)
    for name in ["Oct 2026", "Nov 2026"]:
        wb.create_sheet(name).append(["price_date", "symbol"])
    wb.save(path)
    assert mr.current_list(D(2026, 12, 1), path) == "Nov 2026"
    assert mr.current_list(D(2026, 11, 15), path) == "Nov 2026"
    assert mr.current_list(D(2026, 12, 1), tmp_path / "none.xlsx") is None


def test_comparison_only_picks_are_not_told_to_exit():
    s = mr.status_now
    assert s({"rank": 45, "why": "ranked"}, comparison_only=True) == "Comparison only"
    assert s({"rank": 9, "why": "ranked"}, comparison_only=True) == "Enter / hold"
    assert s({"rank": None, "why": "below_200dma"},
             comparison_only=True) == "Exit: below 200 DMA"
