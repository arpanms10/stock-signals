"""How the recorded momentum picks have done since the day they were recorded.

scripts/record_momentum.py writes each month's top band, at that day's prices,
to history/momentum_picks.xlsx (one tab per month). This module reads a month
back and measures every pick from its price date to the latest close, against
the benchmark over the same dates.

Returns use split/bonus-adjusted closes from the price store at BOTH ends, so a
split after the record does not read as a crash. The price written in the
record is shown alongside; where the store has no close for the price date the
record's own price is used instead.

Equal weight, no costs, no exits: this is "what the list did", not what a
traded book would have earned.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pandas as pd

PATH = Path(__file__).resolve().parents[1] / "history" / "momentum_picks.xlsx"


def months(path: Path = PATH) -> list[str]:
    """Tab names in workbook order (oldest first); empty if nothing recorded."""
    if not Path(path).exists():
        return []
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def load_month(sheet: str, path: Path = PATH) -> pd.DataFrame:
    df = pd.read_excel(path, sheet_name=sheet)
    for c in ("recorded_on", "price_date"):
        if c in df:
            df[c] = pd.to_datetime(df[c]).dt.date
    return df


def recent_symbols(n_months: int = 3, path: Path = PATH) -> set[str]:
    """Every symbol in the last few recorded months -- so their fundamentals
    get fetched and the Quality column has something to show."""
    out: set[str] = set()
    for sheet in months(path)[-n_months:]:
        try:
            out |= set(load_month(sheet, path)["symbol"].dropna().astype(str))
        except Exception:
            continue
    return out


def _close_on(df: pd.DataFrame, day: dt.date) -> float | None:
    """Close on `day`, or the last one before it (a holiday record)."""
    if df is None or df.empty:
        return None
    s = df[df["date"] <= day]
    return float(s["close"].iloc[-1]) if not s.empty else None


def performance(month: pd.DataFrame, con=None) -> tuple[pd.DataFrame, dict]:
    """One row per pick, plus the benchmark's move over the same dates.

    Returns (table, bench) where bench = {name, start, end, last_date, ret_pct}.
    """
    from data import store
    con = con or store.connect()
    if month.empty:
        return pd.DataFrame(), {}
    start = month["price_date"].iloc[0]
    bench_name = month["benchmark"].iloc[0] if "benchmark" in month else None
    bidx = store.load_index(con, bench_name) if bench_name else pd.DataFrame()
    b_start = _close_on(bidx, start) if not bidx.empty else None
    if b_start is None and "benchmark_close" in month:
        b_start = month["benchmark_close"].iloc[0]
    b_end = float(bidx["close"].iloc[-1]) if not bidx.empty else None
    b_last = bidx["date"].iloc[-1] if not bidx.empty else None
    b_ret = 100 * (b_end / b_start - 1) if b_start and b_end else None

    rows = []
    for _, p in month.iterrows():
        sym = str(p["symbol"])
        px = store.load_prices(con, sym, adjusted=True)
        entry = _close_on(px, start)
        if entry is None:
            entry = p.get("price")
        last = float(px["close"].iloc[-1]) if not px.empty else None
        last_date = px["date"].iloc[-1] if not px.empty else None
        ret = 100 * (last / entry - 1) if entry and last else None
        # Index return to the stock's own last close, so a suspended or
        # stale stock is not compared with a longer index run.
        b_to = _close_on(bidx, last_date) if last_date and not bidx.empty else None
        b_r = 100 * (b_to / b_start - 1) if b_to and b_start else None
        worst = None
        if not px.empty and entry:
            since = px[px["date"] > start]
            if not since.empty:
                worst = 100 * (float(since["close"].min()) / entry - 1)
        rows.append({
            "symbol": sym, "list": p.get("list"),
            "rank_main": p.get("rank_main"), "rank_cmp": p.get("rank_cmp"),
            "rec_price": p.get("price"), "last_price": last,
            "last_date": last_date, "ret_pct": ret,
            "bench_pct": b_r,
            "excess_pct": ret - b_r if ret is not None and b_r is not None else None,
            "worst_pct": worst, "sector": p.get("sector"),
        })
    out = pd.DataFrame(rows).sort_values("ret_pct", ascending=False,
                                         na_position="last")
    return out.reset_index(drop=True), {
        "name": bench_name, "start": start, "last_date": b_last, "ret_pct": b_ret}


def status_now(info: dict | None, enter_rank: int = 15,
               exit_rank: int = 30, comparison_only: bool = False) -> str:
    """The strategy's verdict on a recorded pick today, from its current
    main-lookback standing (ui.service.Snapshot.main_status).

    Enter while in the top `enter_rank`; hold (no new money) up to
    `exit_rank`; exit past it or below the 200 DMA, which takes a stock out
    of the ranking. Outside the ranked universe is not an exit signal -- the
    stock is simply not measured -- so it says so rather than guessing.
    """
    if info is None:
        return "Unranked: outside universe"
    if info.get("why") == "below_200dma":
        return "Exit: below 200 DMA"
    if info.get("why") == "too_little_history":
        return "Unranked: too little history"
    r = info.get("rank")
    if r is None:
        return "Unranked: outside universe"
    if r <= enter_rank:
        return "Enter / hold"
    if comparison_only:
        # On the list for the comparison lookback alone: the main rule never
        # bought it, so "exit" would mislead.
        return "Comparison only"
    if r <= exit_rank:
        return "Hold (no new entry)"
    return f"Exit: rank past {exit_rank}"


def summary(table: pd.DataFrame, n_hold: int | None = None) -> pd.DataFrame:
    """Equal-weight averages by group: everything, each list, and the main
    ranking's top n (what the monthly strategy would actually hold)."""
    if table.empty:
        return pd.DataFrame()
    groups = [("All picks", table)]
    if n_hold:
        groups.append((f"Main rank top {n_hold} (the strategy's book)",
                       table[table["rank_main"].fillna(10**6) <= n_hold]))
    for name in ["Both", *sorted(x for x in table["list"].dropna().unique()
                                 if x != "Both")]:
        groups.append((name, table[table["list"] == name]))
    rows = []
    for name, g in groups:
        g = g.dropna(subset=["ret_pct"])
        if g.empty:
            continue
        ex = g["excess_pct"].dropna()
        rows.append({
            "group": name, "n": len(g),
            "avg_ret": g["ret_pct"].mean(), "median_ret": g["ret_pct"].median(),
            "avg_excess": ex.mean() if not ex.empty else None,
            "beat_index": 100 * (ex > 0).mean() if not ex.empty else None,
            "up": 100 * (g["ret_pct"] > 0).mean(),
        })
    return pd.DataFrame(rows)


def recommended_since(path: Path = PATH) -> dict[str, dict]:
    """When each stock on the latest recorded month was first recommended.

    Counts back through consecutive monthly records: a stock on the list in
    Oct and Nov is "since Oct", but one on in Sep, off in Oct and back in Nov
    is "since Nov" -- it left the list, so the older date no longer applies.
    Returns {symbol: {"since": price date, "months": months on the list}}
    for stocks in the latest month only.
    """
    sheets = months(path)
    if not sheets:
        return {}
    by_month = []
    for sheet in sheets:
        try:
            m = load_month(sheet, path)
        except Exception:
            continue
        if m.empty:
            continue
        by_month.append((m["price_date"].iloc[0],
                         set(m["symbol"].dropna().astype(str))))
    if not by_month:
        return {}
    out: dict[str, dict] = {}
    for sym in by_month[-1][1]:
        since, n = by_month[-1][0], 0
        for day, syms in reversed(by_month):
            if sym not in syms:
                break
            since, n = day, n + 1
        out[sym] = {"since": since, "months": n}
    return out


def sheet_for(month_start: dt.date) -> str:
    """Tab name for the month a list is FOR, like "Dec 2026"."""
    return f"{month_start:%b %Y}"


def month_plan(today: dt.date, market_days: list) -> dict:
    """Which list today's month should show, and whether it can be made yet.

    A month's list is ranked once, on the previous month's last close -- the
    December list on the 30 Nov close -- and then held for the whole month.
    Making it again on the 15th gives the same list, because it is still
    ranked on that same close.

    `ready` is False until the store has the previous month's last trading
    day: either a day in this month is already in (so the month-end close
    must be too), or the latest day reaches the previous month's last
    weekday. A holiday on that weekday just means waiting for this month's
    first close.

    Returns {sheet, month_start, upto (date | None), ready, latest}.
    """
    days = sorted(d if isinstance(d, dt.date) else dt.date.fromisoformat(str(d))
                  for d in market_days)
    first = today.replace(day=1)
    prev_end = first - dt.timedelta(days=1)
    last_weekday = prev_end - dt.timedelta(days=max(0, prev_end.weekday() - 4))
    before = [d for d in days if d < first]
    latest = days[-1] if days else None
    upto = before[-1] if before else None
    ready = bool(upto) and (latest >= first or upto >= last_weekday)
    return {"sheet": sheet_for(first), "month_start": first, "upto": upto,
            "ready": ready, "latest": latest}


def current_list(today: dt.date | None = None, path: Path = PATH) -> str | None:
    """The tab the main table shows: this month's if made, else the latest."""
    today = today or dt.date.today()
    sheets = months(path)
    want = sheet_for(today.replace(day=1))
    if want in sheets:
        return want
    return sheets[-1] if sheets else None
