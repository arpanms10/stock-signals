"""Ideas › Momentum: every stock in the top band on either lookback.

The old Momentum tab, moved, with the ranking settings beside it.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from records import momentum_record as mr
from ui import state

SCREENER = "https://www.screener.in/company/{}/"


def render() -> None:
    snap = state.snapshot()
    state.page_title("Momentum", f"Data through {snap.as_of} · market {snap.regime}")
    with st.expander("Ranking settings"):
        state.ranking_settings()
    lbs = getattr(snap, "lookbacks", None) or []
    t = state.with_results(state.with_quality_note(
        pd.DataFrame(getattr(snap, "momentum_table", None) or [])))
    if len(lbs) < 2 or t.empty:
        st.info("Needs a ranked universe and `compare_lookback_months` in "
                "config/scoring.yaml. Press Recompute after a data refresh.")
    else:
        a, b = lbs[0], lbs[1]
        # Rows not exclusive to the comparison list are the main top band.
        n_top = int((t["status"] != f"{b}M only").sum())
        both = t[t["status"] == "Both"]
        st.caption(
            f"Every stock in the top {n_top} on either momentum lookback. "
            f"**{a}M** is the main ranking: return from {a} months ago to 1 "
            f"month ago, divided by volatility (a calm rise scores above a "
            f"violent one of the same size). **{b}M** is the same on {b} "
            "months, shown for comparison. *Both* = top band on each.")

        m1, m2, m3, m4 = st.columns(4)
        m1.metric(f"Top {n_top} on both", f"{len(both)}")
        m2.metric(f"{a}M only", f"{int((t['status'] == f'{a}M only').sum())}")
        m3.metric(f"{b}M only", f"{int((t['status'] == f'{b}M only').sum())}")
        m4.metric("Market regime", snap.regime,
                  help="Shown for context only. Neither the advice nor the "
                       "backtest changes in RISK-OFF.")

        f1, f2 = st.columns([3, 2])
        pick = f1.segmented_control(
            "Show", ["All", "Both", f"{a}M only", f"{b}M only"],
            default="All", key="mom_filter")
        held_only = f2.checkbox("Only what I hold", value=False, key="mom_held")
        view = t if pick in (None, "All") else t[t["status"] == pick]
        if held_only:
            view = view[view["held"]]

        since = _since(mr.PATH.stat().st_mtime if mr.PATH.exists() else 0.0)
        view = view.assign(
            link=[SCREENER.format(s) for s in view["symbol"]],
            rec_since=[(since.get(s) or {}).get("since") for s in view["symbol"]],
            rec_months=[(since.get(s) or {}).get("months") for s in view["symbol"]])
        cols = ["symbol", "status", "rec_since", "rec_months", "rank_main", "score_main", "rank_cmp",
                "score_cmp", "price", "ret_main", "ret_cmp", "ret_1m", "vol",
                "quality", "quality_note", "link", "results", "sector", "held"]
        # The note only explains a blank Quality bar; drop it when none is blank.
        if not (view["quality_note"] != "").any():
            cols.remove("quality_note")
        st.dataframe(
            view[cols]
            .rename(columns={
                "symbol": "Stock", "status": "On list",
                "rank_main": f"{a}M rank", "score_main": f"{a}M score",
                "rank_cmp": f"{b}M rank", "score_cmp": f"{b}M score",
                "price": "Price", "ret_main": f"{a}M %", "ret_cmp": f"{b}M %",
                "ret_1m": "1M %", "vol": "Vol %", "quality": "Quality",
                "sector": "Sector", "held": "Held", "link": "Fundamentals",
                "rec_since": "Recommended", "rec_months": "Months"}),
            hide_index=True, width='stretch',
            height=min(38 + 35 * len(view), 1100),
            column_config={
                f"{a}M rank": st.column_config.NumberColumn(
                    format="%d", help=f"Main ranking ({a}-1 momentum)"),
                f"{a}M score": st.column_config.NumberColumn(
                    format="%.0f", help=f"Return from {a} months ago to 1 "
                                        "month ago, divided by volatility"),
                f"{b}M rank": st.column_config.NumberColumn(
                    format="%d", help=f"Rank on {b}-1 momentum; blank if the "
                                      "stock does not qualify there"),
                f"{b}M score": st.column_config.NumberColumn(
                    format="%.0f", help=f"Return from {b} months ago to 1 "
                                        "month ago, divided by volatility"),
                "Price": st.column_config.NumberColumn(format="₹%.2f"),
                f"{a}M %": st.column_config.NumberColumn(
                    format="%.1f%%", help=f"Plain price return, last {a} months"),
                f"{b}M %": st.column_config.NumberColumn(
                    format="%.1f%%", help=f"Plain price return, last {b} months"),
                "1M %": st.column_config.NumberColumn(
                    format="%.1f%%", help="Last month. Left out of both scores: "
                                          "short-term moves tend to reverse"),
                "Vol %": st.column_config.NumberColumn(
                    format="%.0f%%", help="Annualised volatility, last year"),
                "Quality": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"),
                "Recommended": st.column_config.DateColumn(
                    format="DD MMM YYYY",
                    help="Price date of the monthly record that first put this "
                         "stock on the list, counting back through consecutive "
                         "months -- if it dropped off and came back, the date "
                         "restarts. Blank: joined since the last record (the "
                         "weekly job records once a month)."),
                "Months": st.column_config.NumberColumn(
                    format="%d", help="Consecutive monthly records it has been on"),
                "quality_note": state.QUALITY_NOTE,
                "Fundamentals": st.column_config.LinkColumn(
                    display_text="screener.in",
                    help="The company's results, ratios and shareholding on "
                         "screener.in -- the detail behind the Quality score"),
                "results": state.RESULTS_COL,
                "Held": st.column_config.CheckboxColumn(),
            })
        st.caption("Scores are only comparable within one column: a 9M and a "
                   "12M score measure different windows.")
        _fetch_missing(t)

        _performance()

        with st.expander("How has each approach done?"):
            st.markdown(
                "Run the backtest on your own data to see: "
                "`PYTHONPATH=. .venv/bin/python research/run_pit_momentum.py` "
                "(add `--shuffle 10` for random-pick controls). "
                "How to read the output is in `docs/validation.md`.")


def _fetch_missing(t: pd.DataFrame) -> None:
    """One click to fetch fundamentals for the names with no Quality score."""
    missing = sorted(t.loc[t["quality_note"] == "Not fetched", "symbol"])
    if not missing:
        return
    c1, c2 = st.columns([3, 1], vertical_alignment="center")
    c1.caption(f"{len(missing)} stock(s) have no fundamentals on file yet: "
               f"{', '.join(missing)}. The weekly job fetches recorded picks; "
               "names that joined the list since then need a fetch.")
    if c2.button(f"Fetch {len(missing)}", key="mom_fetch_fund", width="stretch"):
        state.run_and_reload("Fetch fundamentals",
                             ["scripts/fetch_fundamentals.py", "--symbols", *missing])


@st.cache_data(ttl=900, show_spinner=False)
def _since(mtime: float) -> dict:
    return mr.recommended_since()


@st.cache_data(ttl=900, show_spinner="Measuring the recorded picks...")
def _perf(sheet: str, mtime: float):
    month = mr.load_month(sheet)
    table, bench = mr.performance(month)
    n_hold = int(month["n_hold"].iloc[0]) if "n_hold" in month and len(month) else None
    meta = {"price_date": month["price_date"].iloc[0],
            "recorded_on": month["recorded_on"].iloc[0], "n_hold": n_hold}
    return table, bench, mr.summary(table, n_hold), meta


def _performance() -> None:
    st.markdown("#### Performance since recommendation")
    sheets = mr.months()
    if not sheets:
        st.info("No month recorded yet. The weekly job records each month's "
                "list (scripts/record_momentum.py) into "
                "history/momentum_picks.xlsx.")
        return
    sheet = st.segmented_control("Month recorded", list(reversed(sheets)),
                                 default=sheets[-1], key="mom_perf_month") \
        or sheets[-1]
    table, bench, summ, meta = _perf(sheet, mr.PATH.stat().st_mtime)
    if table.empty:
        st.info(f"Nothing recorded in {sheet}.")
        return
    snap = state.snapshot()
    ms = getattr(snap, "main_status", None) or {}
    enter, exit_ = getattr(snap, "enter_rank", 15), getattr(snap, "exit_rank", 30)
    table = table.copy()
    table.insert(2, "status", [mr.status_now(ms.get(s), enter, exit_)
                               for s in table["symbol"]])
    table.insert(4, "rank_now", [(ms.get(s) or {}).get("rank")
                                 for s in table["symbol"]])
    rebuilt = meta["recorded_on"] and meta["recorded_on"] > meta["price_date"] \
        + pd.Timedelta(days=7)
    st.caption(
        f"Every stock on the list at the close of **{meta['price_date']:%d %b %Y}**, "
        f"measured to its latest close (data through {bench.get('last_date')}). "
        "Equal weight, no costs, no exits -- what the list did, not what a "
        "traded book would have earned. Prices are split/bonus-adjusted."
        + (f" This month was rebuilt on {meta['recorded_on']:%d %b %Y} from "
           "prices up to the date shown, after the original record was lost."
           if rebuilt else ""))

    all_row = summ.iloc[0]
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Average pick", f"{all_row['avg_ret']:+.1f}%",
              help=f"Median {all_row['median_ret']:+.1f}%")
    m2.metric(bench.get("name") or "Benchmark",
              f"{bench['ret_pct']:+.1f}%" if bench.get("ret_pct") is not None else "--",
              help="Same start date, to its latest close")
    m3.metric("Average vs index",
              f"{all_row['avg_excess']:+.1f} pts"
              if pd.notna(all_row["avg_excess"]) else "--")
    m4.metric("Beat the index",
              f"{all_row['beat_index']:.0f}% of {int(all_row['n'])}"
              if pd.notna(all_row["beat_index"]) else "--")

    st.dataframe(
        summ.rename(columns={"group": "Group", "n": "Stocks",
                             "avg_ret": "Avg %", "median_ret": "Median %",
                             "avg_excess": "Avg vs index", "beat_index": "Beat index",
                             "up": "Up"}),
        hide_index=True, width="stretch",
        column_config={
            "Avg %": st.column_config.NumberColumn(format="%+.1f%%"),
            "Median %": st.column_config.NumberColumn(format="%+.1f%%"),
            "Avg vs index": st.column_config.NumberColumn(
                format="%+.1f", help="Average of each pick's return minus the "
                                     "index's over the same dates, in points"),
            "Beat index": st.column_config.NumberColumn(format="%.0f%%"),
            "Up": st.column_config.NumberColumn(
                format="%.0f%%", help="Share of picks above their recorded price"),
        })

    st.dataframe(
        table.rename(columns={
            "symbol": "Stock", "list": "On list", "status": "Status now",
            "rank_now": "Rank now", "rank_main": "Main rank",
            "rank_cmp": "Cmp rank", "rec_price": "Price then",
            "last_price": "Price now", "last_date": "As of", "ret_pct": "Return",
            "bench_pct": "Index", "excess_pct": "vs index",
            "worst_pct": "Worst", "sector": "Sector"}),
        hide_index=True, width="stretch",
        height=min(38 + 35 * len(table), 900),
        column_config={
            "Status now": st.column_config.TextColumn(
                help=f"The strategy's rule on today's ranking (data through "
                     f"{snap.as_of}), checked at each monthly rebalance: "
                     f"enter in the top {enter}; hold but add nothing from "
                     f"{enter + 1} to {exit_}; exit past {exit_} or below the "
                     "200-day average. Outside universe = no longer among the "
                     "most liquid stocks ranked, which is not an exit signal."),
            "Rank now": st.column_config.NumberColumn(
                format="%d", help="Main-lookback rank today; blank if unranked"),
            "Main rank": st.column_config.NumberColumn(
                format="%d", help="Main-lookback rank on the recorded day"),
            "Cmp rank": st.column_config.NumberColumn(format="%d"),
            "Price then": st.column_config.NumberColumn(
                format="₹%.2f", help="As recorded on the day"),
            "Price now": st.column_config.NumberColumn(format="₹%.2f"),
            "Return": st.column_config.NumberColumn(
                format="%+.1f%%", help="From the recorded day's close, "
                                       "split/bonus-adjusted"),
            "Index": st.column_config.NumberColumn(
                format="%+.1f%%", help="Benchmark over the same dates"),
            "vs index": st.column_config.NumberColumn(format="%+.1f"),
            "Worst": st.column_config.NumberColumn(
                format="%+.1f%%", help="Lowest close since the record, vs the "
                                       "price then"),
        })
    st.caption("One month is far too short to judge the strategy; the point "
               "is to build the record. Each month adds a tab, and the "
               "earliest ones become meaningful after six to twelve months.")
