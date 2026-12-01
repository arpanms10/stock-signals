"""Ideas › Momentum: this month's momentum list, held for the month.

The main table is the month's list, ranked once on the previous month's last
close (records/momentum_record.month_plan) and saved to
history/momentum_picks.xlsx. It does not change during the month; only the
live columns do -- price, return since the list, today's rank and the
strategy's status (enter / hold / exit). Recompute makes the new month's list
when it is due. Below it, every recorded month's performance.
"""
from __future__ import annotations

import datetime as dt

import pandas as pd
import streamlit as st

from records import momentum_record as mr
from ui import service, state

SCREENER = "https://www.screener.in/company/{}/"


@st.cache_data(ttl=300, show_spinner=False)
def _plan(today: dt.date) -> dict:
    from data import bhavcopy as bc
    mkt = bc.connect(str(service.ROOT / "data" / "market.db"))
    return mr.month_plan(today, bc.have_days(mkt))


def _list_due() -> tuple[dict, bool]:
    plan = _plan(dt.date.today())
    return plan, plan["sheet"] not in mr.months()


def _make_list(plan: dict, where=None) -> bool:
    """Run the recorder with live output; it reloads the page on success."""
    state.run_and_reload(f"Make the {plan['sheet']} list",
                         ["scripts/record_momentum.py"], where)
    return True


def _on_recompute() -> bool:
    _plan.clear()
    plan, due = _list_due()
    if due and plan["ready"]:
        return _make_list(plan)
    return False


@st.cache_data(ttl=900, show_spinner=False)
def _quality(symbols: tuple[str, ...], mtime: float) -> dict:
    from scoring import fundamentals as fu
    q = fu.score_all(list(symbols))
    return {s: (v.score, fu.quality_note(v)) for s, v in q.items()}


def render() -> None:
    snap = state.snapshot()
    state.page_title("Momentum", f"Data through {snap.as_of} · market {snap.regime}")
    with st.expander("Ranking settings"):
        state.ranking_settings(on_recompute=_on_recompute)

    plan, due = _list_due()
    if due:
        _pending(plan)
    sheet = mr.current_list()
    if sheet is None:
        st.info("No momentum list made yet. Press **Recompute** (under Ranking "
                "settings) after a price refresh.")
    else:
        _main_table(snap, sheet)

    _performance()

    with st.expander("Today's live ranking (changes daily; not the list)"):
        _live_ranking(snap)

    with st.expander("How has each approach done?"):
        st.markdown(
            "Run the backtest on your own data to see: "
            "`PYTHONPATH=. .venv/bin/python research/run_pit_momentum.py` "
            "(add `--shuffle 10` for random-pick controls). "
            "How to read the output is in `docs/validation.md`.")


def _pending(plan: dict) -> None:
    """This month's list is not made yet: say why, and offer to make it."""
    prev = plan["month_start"] - dt.timedelta(days=1)
    if not plan["ready"]:
        st.warning(
            f"The **{plan['sheet']}** list is ranked on {prev:%B}'s last close, "
            f"and the latest price in the store is {plan['latest']}. Refresh "
            "prices, then press Recompute. Until then the table shows the "
            "previous list.")
        return
    c1, c2 = st.columns([3, 1], vertical_alignment="center")
    c1.info(f"The **{plan['sheet']}** list is due: it will be ranked on the "
            f"{plan['upto']:%d %b %Y} close and then held for the month. "
            "Press Recompute or make it here (about a minute).")
    if c2.button(f"Make {plan['sheet']} list", key="mom_make_list",
                 width="stretch", type="primary"):
        _make_list(plan)


def _main_table(snap, sheet: str) -> None:
    month = mr.load_month(sheet)
    if month.empty:
        st.info(f"The {sheet} list is empty.")
        return
    a = int(month["lookback_main"].iloc[0]) if "lookback_main" in month else 9
    b = int(month["lookback_cmp"].iloc[0]) if "lookback_cmp" in month else 12
    price_date = month["price_date"].iloc[0]
    perf, bench, _, meta = _perf(sheet, mr.PATH.stat().st_mtime)
    live = perf.set_index("symbol") if not perf.empty else pd.DataFrame()
    ms = getattr(snap, "main_status", None) or {}
    enter, exit_ = getattr(snap, "enter_rank", 15), getattr(snap, "exit_rank", 30)
    held = {h["symbol"] for h in (snap.holdings or [])}
    fpath = service.ROOT / "config" / "fundamentals.csv"
    qual = _quality(tuple(sorted(month["symbol"].astype(str))),
                    fpath.stat().st_mtime if fpath.exists() else 0.0)

    t = month.rename(columns={"list": "status"}).copy()
    cmp_label = f"{b}M only"
    t["state"] = [mr.status_now(ms.get(s), enter, exit_, comparison_only=(l == cmp_label))
                  for s, l in zip(t["symbol"], t["status"])]
    t["rank_now"] = [(ms.get(s) or {}).get("rank") for s in t["symbol"]]
    for col in ("last_price", "ret_pct", "excess_pct"):
        t[col] = [live[col].get(s) if col in live else None for s in t["symbol"]]
    t["quality"] = [qual.get(s, (None, None))[0] for s in t["symbol"]]
    t["quality_note"] = [qual.get(s, (None, None))[1] or "" for s in t["symbol"]]
    t["held"] = t["symbol"].isin(held)
    t = state.with_momentum_since(state.with_results(t)).assign(
        link=[SCREENER.format(s) for s in t["symbol"]])

    this_month = sheet == mr.sheet_for(dt.date.today().replace(day=1))
    st.markdown(f"#### {sheet} list")
    st.caption(
        f"Ranked once on the **{price_date:%d %b %Y}** close and held for the "
        "month: the stocks, ranks and scores do not change until next month's "
        "list. Live columns (Status now, Rank now, Price now, Return) use the "
        f"latest close, {snap.as_of}. **{a}M** is the main ranking: return "
        f"from {a} months ago to 1 month ago, divided by volatility. **{b}M** "
        f"is the same on {b} months, for comparison. *Both* = top band on each."
        + ("" if this_month else " This is last month's list; this month's is "
           "not made yet."))

    # First month on the list: no earlier consecutive list named it.
    t["new"] = t["rec_months"].fillna(1).astype(int) == 1
    n_exit = int(t["state"].str.startswith("Exit").sum())
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("On the list", f"{len(t)}",
              help=f"{int((t['status'] == 'Both').sum())} on both lookbacks, "
                   f"{int((t['status'] == f'{a}M only').sum())} {a}M only, "
                   f"{int((t['status'] == cmp_label).sum())} {b}M only")
    m2.metric("New this month", f"{int(t['new'].sum())}",
              help="First month on the list; the rest were on last month's too")
    m3.metric("Exit signals now", f"{n_exit}",
              help=f"Past rank {exit_} or below the 200-day average on the "
                   "latest close. The strategy acts on them at the monthly "
                   "rebalance.")
    m4.metric("Market regime", snap.regime,
              help="Shown for context only. Neither the advice nor the "
                   "backtest changes in RISK-OFF.")

    f1, f2 = st.columns([3, 2])
    pick = f1.segmented_control(
        "Show", ["All", "New this month", "Both", f"{a}M only", cmp_label,
                 "Exit signals"],
        default="All", key="mom_filter")
    held_only = f2.checkbox("Only what I hold", value=False, key="mom_held")
    if pick == "Exit signals":
        view = t[t["state"].str.startswith("Exit")]
    elif pick == "New this month":
        view = t[t["new"]]
    else:
        view = t if pick in (None, "All") else t[t["status"] == pick]
    if held_only:
        view = view[view["held"]]

    cols = ["symbol", "new", "status", "state", "rec_since", "rec_months", "rank_main",
            "rank_now", "score_main", "rank_cmp", "score_cmp", "price",
            "last_price", "ret_pct", "excess_pct", "ret_main_pct", "ret_cmp_pct",
            "ret_1m_pct", "vol_pct", "quality", "quality_note", "link",
            "results", "sector", "held"]
    if not (view["quality_note"] != "").any():
        cols.remove("quality_note")
    st.dataframe(
        view[cols].rename(columns={
            "symbol": "Stock", "status": "On list", "state": "Status now",
            "new": "New", "rec_since": "On list since", "rec_months": "Months",
            "rank_main": f"{a}M rank", "rank_now": "Rank now",
            "score_main": f"{a}M score", "rank_cmp": f"{b}M rank",
            "score_cmp": f"{b}M score", "price": "Price then",
            "last_price": "Price now", "ret_pct": "Return", "excess_pct": "vs index",
            "ret_main_pct": f"{a}M %", "ret_cmp_pct": f"{b}M %",
            "ret_1m_pct": "1M %", "vol_pct": "Vol %", "quality": "Quality",
            "sector": "Sector", "held": "Held", "link": "Fundamentals"}),
        hide_index=True, width="stretch",
        height=min(38 + 35 * len(view), 1100), key="mom_main_table",
        column_config={
            "Status now": st.column_config.TextColumn(
                help=f"The strategy's rule on the latest close: enter in the "
                     f"top {enter} of the {a}M ranking; hold but add nothing "
                     f"from {enter + 1} to {exit_}; exit past {exit_} or below "
                     "the 200-day average. Comparison only = on the list for "
                     f"{b}M alone and not in the {a}M top {enter}. Outside "
                     "universe = no longer among the most liquid stocks "
                     "ranked, which is not an exit signal."),
            "New": st.column_config.CheckboxColumn(
                help="First month on the list. Unticked: also on last "
                     "month's list, picked again this month"),
            "On list since": st.column_config.DateColumn(
                format="DD MMM YYYY",
                help="Every row is on this month's list. This is the ranking "
                     "date of the first list in its current unbroken run of "
                     "months -- how long the trend has held. Dropping off "
                     "the list restarts it."),
            "Months": st.column_config.NumberColumn(
                format="%d", help="Consecutive monthly lists it has been on"),
            f"{a}M rank": st.column_config.NumberColumn(
                format="%d", help=f"Rank when the list was made ({a}-1 momentum)"),
            "Rank now": st.column_config.NumberColumn(
                format="%d", help=f"{a}M rank on the latest close; blank if unranked"),
            f"{a}M score": st.column_config.NumberColumn(
                format="%.0f", help=f"Return from {a} months ago to 1 month "
                                    "ago, divided by volatility"),
            f"{b}M rank": st.column_config.NumberColumn(
                format="%d", help=f"Rank on {b}-1 momentum when the list was made"),
            f"{b}M score": st.column_config.NumberColumn(format="%.0f"),
            "Price then": st.column_config.NumberColumn(
                format="₹%.2f", help="Close the list was ranked on"),
            "Price now": st.column_config.NumberColumn(format="₹%.2f"),
            "Return": st.column_config.NumberColumn(
                format="%+.1f%%", help="Since the list's close, split/bonus-adjusted"),
            "vs index": st.column_config.NumberColumn(
                format="%+.1f", help=f"Return minus {bench.get('name') or 'the index'}"
                                     " over the same dates, in points"),
            f"{a}M %": st.column_config.NumberColumn(
                format="%.1f%%", help=f"Plain price return, {a} months to the list date"),
            f"{b}M %": st.column_config.NumberColumn(
                format="%.1f%%", help=f"Plain price return, {b} months to the list date"),
            "1M %": st.column_config.NumberColumn(
                format="%.1f%%", help="Last month before the list. Left out of "
                                      "both scores: short-term moves tend to reverse"),
            "Vol %": st.column_config.NumberColumn(
                format="%.0f%%", help="Annualised volatility, year to the list date"),
            "Quality": st.column_config.ProgressColumn(
                min_value=0, max_value=100, format="%d"),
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


def _live_ranking(snap) -> None:
    """Today's top band, recomputed on every refresh -- for reference only."""
    lbs = getattr(snap, "lookbacks", None) or []
    t = pd.DataFrame(getattr(snap, "momentum_table", None) or [])
    if len(lbs) < 2 or t.empty:
        st.caption("No live ranking: press Recompute after a data refresh.")
        return
    a, b = lbs[0], lbs[1]
    st.caption("The top band on today's close. It moves every day; the list "
               "above is what the strategy holds to for the month.")
    st.dataframe(
        t[["symbol", "status", "rank_main", "rank_cmp", "price", "ret_main",
           "ret_1m", "sector"]].rename(columns={
            "symbol": "Stock", "status": "On list", "rank_main": f"{a}M rank",
            "rank_cmp": f"{b}M rank", "price": "Price", "ret_main": f"{a}M %",
            "ret_1m": "1M %", "sector": "Sector"}),
        hide_index=True, width="stretch",
        column_config={
            f"{a}M rank": st.column_config.NumberColumn(format="%d"),
            f"{b}M rank": st.column_config.NumberColumn(format="%d"),
            "Price": st.column_config.NumberColumn(format="₹%.2f"),
            f"{a}M %": st.column_config.NumberColumn(format="%.1f%%"),
            "1M %": st.column_config.NumberColumn(format="%.1f%%"),
        })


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


@st.cache_data(ttl=900, show_spinner="Measuring the recorded picks...")
def _perf(sheet: str, mtime: float):
    month = mr.load_month(sheet)
    table, bench = mr.performance(month)
    n_hold = int(month["n_hold"].iloc[0]) if "n_hold" in month and len(month) else None
    meta = {"price_date": month["price_date"].iloc[0],
            "recorded_on": month["recorded_on"].iloc[0], "n_hold": n_hold,
            "lookback_cmp": int(month["lookback_cmp"].iloc[0])
            if "lookback_cmp" in month else 12}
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
    cmp_label = f"{meta.get('lookback_cmp', 12)}M only"
    table.insert(2, "status", [mr.status_now(ms.get(s), enter, exit_,
                                             comparison_only=(l == cmp_label))
                               for s, l in zip(table["symbol"], table["list"])])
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
