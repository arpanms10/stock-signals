"""Data layer for the dashboard.

Everything here calls the existing framework modules directly -- there is no
API layer and no second process. Streamlit runs Python in-process, so an HTTP
boundary between the UI and the engine would add serialisation, a port, and a
second copy of the logic to keep in sync, in exchange for nothing.

The whole pipeline (200 symbols, indicators, ranking, scoring) takes ~30s, so
results are cached and refreshed on demand rather than recomputed on every
click.
"""
from __future__ import annotations

import datetime as dt
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scoring import fundamentals as fu           # noqa: E402
from data import instruments as ins           # noqa: E402
from book import portfolio as pf              # noqa: E402
from book import securities as sec
from book import watching as wg               # noqa: E402
from data import bhavcopy as bc     # noqa: E402
from data import freshness as fr    # noqa: E402
from data import store              # noqa: E402
from data.sources import universe as uni  # noqa: E402
from scoring import pipeline, timing      # noqa: E402
from signals import engine as sig         # noqa: E402
from strategy import advisor as adv       # noqa: E402
from strategy import buckets as bk        # noqa: E402
from strategy import momentum as mom      # noqa: E402
from strategy import risk_monitor as rm   # noqa: E402


@dataclass
class Snapshot:
    """Everything both dashboard sections need, computed once."""
    as_of: dt.date
    holdings: list[dict] = field(default_factory=list)
    market: list[dict] = field(default_factory=list)
    book_value: float = 0.0
    regime: str = ""
    regime_detail: str = ""
    split: dict = field(default_factory=dict)
    uncovered: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sector_exposure: list[dict] = field(default_factory=list)
    freshness: list[dict] = field(default_factory=list)
    watching: list[dict] = field(default_factory=list)
    cash: dict = field(default_factory=dict)
    lookbacks: list[int] = field(default_factory=list)
    # Every name top-n on either lookback, with rank and score on both.
    momentum_table: list[dict] = field(default_factory=list)
    # Where every stock in the ranked universe stands on the main lookback:
    # {symbol: {"rank": int | None, "why": "ranked" | "below_200dma" |
    # "too_little_history"}}. A symbol missing here is outside the universe.
    main_status: dict = field(default_factory=dict)
    enter_rank: int = 15
    exit_rank: int = 30


def _levels(row, cfg) -> dict:
    """Trigger levels plus the stop and targets that would apply there."""
    lv = sig.entry_levels(row, cfg)
    out = {"blocked": lv["blocked"], "entries": []}
    for l in lv["levels"]:
        out["entries"].append({
            "rule": l["rule"], "price": l["price"], "pct_away": l["pct_away"],
            "stop": l["stop"], "t1": l.get("t1"), "t2": l.get("t2"),
            "note": l["note"],
        })
    return out


def build(universe: str = "nifty200", universe_size: int = 200,
          upto: dt.date | None = None) -> Snapshot:
    """Compute the full picture. Slow; the caller caches it.

    `upto` rebuilds the picture as it stood on that date: market days, price
    histories and the index are cut there. Used to re-record a month whose
    record was lost; watch-list state is not written in that mode.
    """
    cfg = timing.load_config()
    con = store.connect()
    mkt = bc.connect(str(ROOT / "data" / "market.db"))

    holdings = {h["tradingsymbol"]: h for h in pf.load_holdings()}
    excluded = ins.load_excluded()
    try:
        u = uni.nifty500()
        sectors = dict(zip(u["symbol"], u["sector"]))
    except Exception:
        sectors = {}

    days = sorted(bc.have_days(mkt))
    if upto is not None:
        days = [d for d in days if d <= upto.isoformat()]
    as_of = dt.date.fromisoformat(days[-1]) if days else dt.date.today()
    equities = bc.require_equity_symbols(mkt)
    # The exclusion file is a human-readable record; the ISIN map is the
    # authority. A holding with a fund ISIN is not equity even if etfs.csv is
    # stale or was never written.
    excluded |= {h for h in holdings if h in bc.non_equity_symbols(mkt)}
    pool = bc.universe_on(mkt, as_of, top_n=universe_size) if days else []
    allsyms = sorted(set(pool) | set(holdings))
    frames = pipeline.scored_frames(con, allsyms, cfg)
    if upto is not None:
        # Indicators only look back, so computing on the full history and
        # cutting afterwards gives the same values as computing on the cut.
        frames = {s: f[f["date"] <= upto].reset_index(drop=True)
                  for s, f in frames.items()}
        frames = {s: f for s, f in frames.items() if not f.empty}

    panel = mom.build_panel(frames, cfg, last_only=True)
    ranked = mom.rank_on(panel, max(panel["date"]), cfg, eligible=equities) \
        if not panel.empty \
        else pd.DataFrame()
    # The comparison lookback (12 months by default), and which names are top-n
    # on both. Shown alongside the primary rank, never instead of it.
    lbs = mom.lookbacks(cfg)
    alt_rank_of: dict[str, int] = {}
    in_both: set[str] = set()
    alt = pd.DataFrame()
    if len(lbs) > 1 and not ranked.empty:
        c = mom.with_lookback(cfg, lbs[1])
        p = mom.build_panel(frames, c, last_only=True)
        alt = mom.rank_on(p, max(p["date"]), c, eligible=equities) \
            if not p.empty else pd.DataFrame()
        alt_rank_of = dict(zip(alt.get("symbol", []), alt.get("rank", [])))
        in_both = set(mom.common_top({lbs[0]: ranked, lbs[1]: alt},
                                     cfg["momentum_strategy"]["n_hold"]))
    rank_of = dict(zip(ranked.get("symbol", []), ranked.get("rank", [])))
    main_status: dict[str, dict] = {}
    if not panel.empty:
        last = panel[(panel["date"] == max(panel["date"]))
                     & panel["symbol"].isin(equities)]
        col = "ram" if cfg["momentum_strategy"].get("risk_adjusted", True) else "mom"
        for r in last.itertuples(index=False):
            sym = r.symbol
            if sym in rank_of:
                main_status[sym] = {"rank": int(rank_of[sym]), "why": "ranked"}
            elif pd.isna(getattr(r, col)):
                main_status[sym] = {"rank": None, "why": "too_little_history"}
            else:
                main_status[sym] = {"rank": None, "why": "below_200dma"}
    mom_of = dict(zip(ranked.get("symbol", []), ranked.get("mom", [])))
    liq = bc.liquidity_ranks(mkt, as_of) if days else {}
    qual = fu.score_all(sorted(set(allsyms)), sectors)

    bench = store.load_index(con, cfg["signals"]["regime_index"])
    if upto is not None and not bench.empty:
        bench = bench[bench["date"] <= upto]
    detail = rm.regime_note(bench, cfg)
    # No index history yet (a new install) is "unknown", not risk-off.
    regime = ("RISK-ON" if "RISK-ON" in detail else
              "RISK-OFF" if "RISK-OFF" in detail else "Unknown")

    # ---------------------------------------------------------- holdings
    prices, values, tradeable, uncovered = {}, {}, {}, []
    for sym, h in holdings.items():
        kind = sec.classify(sym, h.get("isin", "")).kind
        if sym in excluded or kind != sec.EQUITY:
            label = sec.KIND_LABEL[kind] if kind != sec.EQUITY else "fund / ETF"
            uncovered.append({"symbol": sym, "qty": h.get("quantity"),
                              "why": f"{label} -- not company equity"})
            continue
        if sym not in frames:
            uncovered.append({"symbol": sym, "qty": h.get("quantity"),
                              "why": "no price history on file"})
            continue
        prices[sym] = float(frames[sym]["close"].iloc[-1])
        values[sym] = prices[sym] * float(h.get("quantity") or 0)
        tradeable[sym] = h
    book = sum(values.values())

    sector_val: dict[str, float] = {}
    for s, v in values.items():
        key = sectors.get(s, "Unknown")
        sector_val[key] = sector_val.get(key, 0.0) + v
    cap = cfg["risk"]["max_sector_pct"]
    over = {k for k, v in sector_val.items() if book and 100 * v / book > cap}
    sector_exposure = sorted(
        ({"sector": k, "value": v, "pct": 100 * v / book if book else 0,
          "over_cap": k in over} for k, v in sector_val.items()),
        key=lambda r: -r["value"])

    buckets = {}
    for sym in tradeable:
        q = qual.get(sym)
        vol = bk.realised_vol(frames[sym])
        buckets[sym] = bk.classify(sym, q.score if q else None, vol,
                                   liq.get(sym), tradeable[sym].get("bucket", ""))

    risks = {sym: rm.holding_status(sym, frames[sym], h, cfg)
             for sym, h in tradeable.items()}
    inputs = {}
    for sym, h in tradeable.items():
        last = frames[sym].iloc[-1]
        inputs[sym] = dict(
            symbol=sym, bucket=buckets[sym][0], holding=h, price=prices[sym],
            value=values[sym], book_value=book, quality=qual.get(sym),
            rank=rank_of.get(sym), rank_universe=len(ranked), risk=risks[sym],
            cfg=cfg,
            row={"sma20": last.get("sma20"), "sma50": last.get("sma50")})
    # Sector trims planned after the exits and sizing trims (two passes).
    advised = adv.advise_book(inputs, values, sectors, qual, book, cfg)
    rows, advices = [], []
    for sym, h in tradeable.items():
        q = qual.get(sym)
        risk = risks[sym]
        last = frames[sym].iloc[-1]
        a = advised[sym]
        advices.append(a)
        rows.append({
            "symbol": sym, "bucket": buckets[sym][0],
            "bucket_why": buckets[sym][1], "action": a.action,
            "urgency": a.urgency, "qty_action": a.qty, "timing": a.timing,
            "tranches": a.tranches, "price": prices[sym], "value": values[sym],
            "pct_of_book": 100 * values[sym] / book if book else 0,
            "quantity": float(h.get("quantity") or 0),
            "avg_price": float(h.get("average_price") or 0),
            "lt_qty": h.get("lt_quantity"), "st_qty": h.get("st_quantity"),
            "pnl_pct": a.pnl_pct, "quality": q.score if q else None,
            "quality_note": fu.quality_note(q),
            "flags": q.flags if q else [], "rank": rank_of.get(sym),
            "momentum": mom_of.get(sym), "sector": sectors.get(sym, "Unknown"),
            "stop": risk.get("stop"), "stop_breached": risk.get("stop_breached"),
            "t1": risk.get("t1"), "t2": risk.get("t2"),
            "t1_hit": risk.get("t1_hit"), "t2_hit": risk.get("t2_hit"),
            "add_stop": risk.get("add_stop"), "add_t1": risk.get("add_t1"),
            "add_t2": risk.get("add_t2"),
            "timing_score": None if pd.isna(last.get("timing_score"))
            else float(last["timing_score"]),
            "sma20": last.get("sma20"), "sma50": last.get("sma50"),
            "sma200": last.get("sma200"), "rsi": last.get("rsi14"),
            "reasons": a.reasons, "tax_note": a.tax_note,
            "estimated_tax": a.estimated_tax, "realised_gain": a.realised_gain,
            "tax_saved": a.tax_saved,
            "drawdown": risk.get("drawdown_from_peak"),
        })

    warnings = adv.sanity_warnings(advices, len(ranked), universe_size)
    split = bk.suggest_split(tradeable, values, {k: v[0] for k, v in buckets.items()})

    # ------------------------------------------------------------ market
    market = []
    n_hold = cfg["momentum_strategy"]["n_hold"]
    for r in ranked.itertuples():
        sym = r.symbol
        f = frames.get(sym)
        if f is None:
            continue
        last = f.iloc[-1]
        q = qual.get(sym)
        market.append({
            "rank": int(r.rank), "symbol": sym, "price": float(last["close"]),
            "momentum": float(r.mom), "vol": 100 * float(r.vol),
            "ram": float(r.ram),
            "ret_12m": mom.trailing_return(f["close"], 12),
            "ret_1m": mom.trailing_return(f["close"], 1),
            "timing_score": None if pd.isna(last.get("timing_score"))
            else float(last["timing_score"]),
            "quality": q.score if q else None,
            "quality_note": fu.quality_note(q),
            "flags": q.flags if q else [],
            "sector": sectors.get(sym, "Unknown"),
            "held": sym in tradeable,
            "in_top": int(r.rank) <= n_hold,
            "rank_alt": alt_rank_of.get(sym),
            "in_both": sym in in_both,
            "rsi": last.get("rsi14"), "sma50": last.get("sma50"),
            "sma200": last.get("sma200"), "atr": last.get("atr14"),
            "levels": _levels(last, cfg),
        })

    # One consolidated table for the Momentum tab: every name in the top n on
    # either lookback, with its rank AND score on both. Built from the
    # rankings directly rather than `market`, because a name can be top-n on
    # the comparison lookback without appearing in the primary ranking.
    def _scores(rk: pd.DataFrame) -> tuple[dict, dict]:
        if rk.empty:
            return {}, {}
        return (dict(zip(rk["symbol"], rk["rank"])),
                dict(zip(rk["symbol"], rk["ram"])))

    main_rank, main_score = _scores(ranked)
    cmp_rank, cmp_score = _scores(alt)
    vol_of = {**dict(zip(alt.get("symbol", []), alt.get("vol", []))),
              **dict(zip(ranked.get("symbol", []), ranked.get("vol", [])))}
    top = (list(ranked["symbol"].head(n_hold)) if not ranked.empty else []) + \
        [x for x in (alt["symbol"].head(n_hold) if not alt.empty else [])
         if x not in set(ranked["symbol"].head(n_hold))]
    momentum_table = []
    for sym in top:
        f = frames.get(sym)
        q = qual.get(sym)
        r_main, r_cmp = main_rank.get(sym), cmp_rank.get(sym)
        on_main = r_main is not None and r_main <= n_hold
        on_cmp = r_cmp is not None and r_cmp <= n_hold
        ret = (lambda mo: mom.trailing_return(f["close"], mo)) if f is not None \
            else (lambda mo: None)
        momentum_table.append({
            "symbol": sym,
            "status": "Both" if on_main and on_cmp else
                      (f"{lbs[0]}M only" if on_main else f"{lbs[-1]}M only"),
            "rank_main": r_main, "score_main": main_score.get(sym),
            "rank_cmp": r_cmp, "score_cmp": cmp_score.get(sym),
            "price": float(f["close"].iloc[-1]) if f is not None else None,
            "ret_main": ret(lbs[0]), "ret_cmp": ret(lbs[-1]), "ret_1m": ret(1),
            "vol": 100 * float(vol_of[sym]) if sym in vol_of else None,
            "quality": q.score if q else None,
            "quality_note": fu.quality_note(q),
            "sector": sectors.get(sym, "Unknown"),
            "held": sym in holdings,
        })
    # Both first, then by main rank (names absent from it sort last).
    momentum_table.sort(key=lambda r: (r["status"] != "Both",
                                       r["rank_main"] or 10**6,
                                       r["rank_cmp"] or 10**6))

    # Watched names carry their own price history, fetched by scripts/run_daily.py.
    watch_prices = {}
    for sym in wg.symbols():
        f = frames.get(sym)
        if f is None:
            f = pipeline.scored_frames(con, [sym], cfg).get(sym)
        if f is not None and not f.empty:
            watch_prices[sym] = float(f["close"].iloc[-1])
    if upto is None:
        wg.fill_missing_baselines(watch_prices)
        wg.update_from_store(con)
    watching = wg.report(watch_prices)

    freshness = freshness_checks(con, mkt)
    cash = adv.apply_cash_constraint(
        advices, prices, qual, 0.0, sectors=sectors, values=values, book=book,
        max_sector_pct=cfg["risk"]["max_sector_pct"],
        min_trade_value=book * cfg["risk"].get("min_trade_pct", 0.0) / 100)
    # apply_cash_constraint can downgrade an ADD to WATCH, so rebuild the rows
    # it touched rather than reporting an action the plan cannot fund.
    by_symbol = {a.symbol: a for a in advices}
    for r in rows:
        a = by_symbol.get(r["symbol"])
        if a:
            r["action"], r["qty_action"] = a.action, a.qty
            r["reasons"] = a.reasons

    return Snapshot(as_of=as_of, holdings=rows, market=market, book_value=book,
                    freshness=freshness, cash=cash, watching=watching,
                    regime=regime, regime_detail=detail, split=split,
                    uncovered=uncovered, warnings=warnings,
                    sector_exposure=sector_exposure, lookbacks=lbs,
                    momentum_table=momentum_table, main_status=main_status,
                    enter_rank=cfg["momentum_strategy"].get("enter_rank", 15),
                    exit_rank=cfg["momentum_strategy"].get("exit_rank", 30))


def freshness_checks(con=None, mkt=None) -> list[dict]:
    """How old each data source is. Cheap (three small queries), so the
    header can show it on every page without building the full snapshot."""
    con = con or store.connect()
    mkt = mkt or bc.connect(str(ROOT / "data" / "market.db"))
    checks = [("market", fr.assess(mkt)), ("prices", fr.assess_prices(con, [])),
              ("fundamentals", fr.assess_fundamentals())]
    return [{"kind": k, "label": c.label, "message": c.message,
             "latest": c.latest} for k, c in checks]


# ------------------------------------------------------------------ scripts

SCRIPTS = {
    "Refresh prices (watchlist + holdings)": ["scripts/run_backfill.py", "--years", "10"],
    "Refresh fundamentals (NSE + Yahoo)": ["scripts/fetch_fundamentals.py"],
    "Refresh holding data (filings, statements, market stats)":
        ["scripts/refresh_holding_data.py"],
    "Update full-market data": ["scripts/run_market_ingest.py", "--years", "10"],
    "Suggest buckets": ["scripts/set_buckets.py"],
    # F&O: the bhavcopy history behind IV percentile, realised vol and the
    # validation's hit rates and reach curves (rewritten on every run).
    "Refresh F&O history + validation": ["scripts/run_fno_backtest.py", "--ingest"],
    # Swing: replays every signal since 2018 and rewrites the summary the
    # Swing tab's Backtest section shows (config/swing_calibration.json).
    "Rerun swing backtest": ["scripts/run_swing.py", "--backtest"],
    # Today's expected ranges: catch the F&O bhavcopy up, record and score.
    "Record Today ranges": ["scripts/record_ranges.py"],
    # Re-measures how often those bands held (config/range_calibration.json).
    "Rerun range calibration": ["scripts/run_range_backtest.py"],
    # Scores new filings for holdings, watch list and picks (Results tab).
    "Check quarterly results": ["scripts/run_results.py"],
    # New filings for the Nifty 200 behind the GARP / QARP tab.
    "Refresh GARP / QARP filings": ["scripts/run_picker.py", "--refresh"],
    # Month-end NAVs of every Direct Growth fund (Mutual funds pages).
    "Refresh fund NAVs": ["scripts/run_mf.py", "--refresh", "--no-holdings"],
    # Rewrites config/mf_calibration.json, the Mutual funds backtest line.
    "Rerun mutual fund backtest": ["scripts/run_mf.py", "--backtest"],
}

# The Data and jobs page, grouped by how often each needs running. Each job:
# (script label, what reads it, freshness kind or None, how long it takes).
# "Suggest buckets" is not a data refresh; it sits on the Stocks page.
JOB_GROUPS = [
    ("Daily · the weekday job runs these", [
        ("Refresh prices (watchlist + holdings)", "Stocks, Swing, Momentum, Market",
         "prices", "minutes"),
        ("Check quarterly results", "Quarterly results, Today", None, "minutes"),
        ("Record Today ranges", "Today", None, "seconds"),
    ]),
    ("Weekly · the Saturday job runs these", [
        ("Refresh fundamentals (NSE + Yahoo)", "Stocks, GARP / QARP, quality scores",
         "fundamentals", "minutes"),
        ("Update full-market data", "Market, Momentum", "market", "about 70 min"),
        ("Refresh F&O history + validation", "F&O", None, "minutes"),
    ]),
    ("Monthly or quarterly", [
        ("Refresh fund NAVs", "Mutual funds, Compare funds", None,
         "seconds; about 25 min the first time"),
        ("Refresh GARP / QARP filings", "GARP / QARP", None, "minutes"),
    ]),
    ("Backtests · recompute the backtest numbers, not the data", [
        ("Rerun swing backtest", "Swing", None, "minutes"),
        ("Rerun range calibration", "Today", None, "seconds"),
        ("Rerun mutual fund backtest", "Mutual funds", None, "about 2 min"),
    ]),
]

# What each job writes, for the "Updated" column where no freshness check
# exists: the file's modification time is when the job last succeeded.
JOB_OUTPUTS = {
    "Check quarterly results": ROOT / "data" / "results",
    "Refresh F&O history + validation": ROOT / "config" / "fno_calibration.json",
    "Refresh fund NAVs": ROOT / "data" / "mf" / "mf.db",
    "Rerun swing backtest": ROOT / "config" / "swing_calibration.json",
    "Record Today ranges": ROOT / "history" / "ranges",
    "Rerun range calibration": ROOT / "config" / "range_calibration.json",
    "Rerun mutual fund backtest": ROOT / "config" / "mf_calibration.json",
}


def run_script(args: list[str]):
    """Run one of the framework scripts, streaming its output.

    A subprocess rather than an in-process call, because these are long and
    chatty: streaming stdout gives real progress, and a hung network fetch
    cannot take the dashboard down with it.
    """
    env_cmd = [sys.executable, *args]
    proc = subprocess.Popen(env_cmd, cwd=str(ROOT), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1,
                            env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin"})
    for line in proc.stdout:
        yield line.rstrip()
    proc.wait()
    yield f"\n[exit code {proc.returncode}]"


# Which script fixes which stale source -- for the button on the warning.
FIXES = {"prices": ("Refresh now", "Refresh prices (watchlist + holdings)"),
         "market": ("Update now", "Update full-market data"),
         "fundamentals": ("Refresh now", "Refresh fundamentals (NSE + Yahoo)")}


def exit_code(lines: list[str]) -> int | None:
    """The code run_script reports as its last line."""
    import re
    for line in reversed(lines):
        m = re.search(r"\[exit code (-?\d+)\]", line)
        if m:
            return int(m.group(1))
    return None
