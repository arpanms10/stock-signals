"""Populate the fundamentals sheet. NSE first, Yahoo for the gaps.

Source precedence, and why:

  NSE (primary)   Authoritative and always in rupees. Yahoo reports Indian IT
                  companies in USD, which silently understated HCLTECH's
                  revenue 85-fold until it was caught. NSE also has the two
                  things Yahoo simply does not carry -- promoter holding
                  history and promoter pledge.
  Yahoo (fill)    Ratios NSE does not publish directly: ROE, ROCE, debt/equity,
                  P/E, and operating cash flow. Currency-independent ratios are
                  safe from any reporter; absolute values are taken from Yahoo
                  ONLY when it reports in INR.

Every field records where it came from, so a wrong number can be traced to a
source rather than guessed at.
"""
from __future__ import annotations
import sys as _sys; from pathlib import Path as _P; _sys.path.insert(0, str(_P(__file__).resolve().parents[1]))  # run from anywhere

import argparse
import csv
import datetime as dt
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

from book import securities as sec
from scoring import fundamentals as fu
from data.sources import nse_fundamentals as nsef

CRORE = 1e7

# Fields NSE is authoritative for. Yahoo never overwrites these.
NSE_FIELDS = ("revenue", "pat", "promoter_pct", "pledge_pct", "interest_cover")
LENDER_FIELDS = ("gnpa_pct", "nnpa_pct", "pcr_pct", "roa_pct",
                 "cost_income_pct", "credit_cost_pct")


def from_nse(sym: str) -> tuple[dict, list[str]]:
    """Results + shareholding + pledge. Returns (fields, sources)."""
    out: dict = {}
    src: list[str] = []

    try:
        r = nsef.latest_results(sym)
        if r.get("revenue") is not None:
            out["revenue"] = r["revenue"]
        if r.get("pat") is not None:
            out["pat"] = r["pat"]
        # EBIT is approximated as PBT + finance costs, which is the standard
        # reconstruction when EBIT is not filed as its own line.
        pbt, fin = r.get("pbt"), r.get("finance_costs")
        if pbt is not None and fin:
            out["interest_cover"] = round((pbt + fin) / abs(fin), 2)
        if out:
            src.append(f"nse-results({r.get('to_date')})")
    except Exception:
        pass

    # Banks file a different schedule entirely. If it parses, this is a lender
    # and the ordinary revenue/PAT figures matter far less than asset quality.
    try:
        lend = nsef.lender_metrics(sym)
        if lend:
            for f in LENDER_FIELDS:
                if lend.get(f) is not None:
                    out[f] = lend[f]
            if lend.get("pat") is not None:
                out["pat"] = lend["pat"]
            src.append(f"nse-lender({lend.get('to_date')})")
    except Exception:
        pass

    try:
        p = nsef.pledge_for(sym)
        if p.get("promoter_pct") is not None:
            out["promoter_pct"] = round(float(p["promoter_pct"]), 2)
        if p.get("pledge_pct") is not None:
            out["pledge_pct"] = p["pledge_pct"]
            src.append(f"nse-shp({p.get('as_of')})")
    except Exception:
        pass
    return out, src


def from_yahoo(sym: str, info_out: dict | None = None) -> tuple[dict, list[str]]:
    """Ratios, plus absolute values only when Yahoo reports in INR.

    `info_out`, when given, receives Yahoo's raw info dict -- the Fundamental
    Analyst reads valuation fields from it without a second request."""
    import yfinance as yf

    out: dict = {}
    t = yf.Ticker(f"{sym}.NS")
    info = t.info or {}
    if info_out is not None:
        info_out.update(info)
    currency = (info.get("financialCurrency") or "INR").upper()

    if info.get("returnOnEquity") is not None:
        out["roe"] = round(info["returnOnEquity"] * 100, 2)
    # Yahoo's debtToEquity is a PERCENTAGE: 10.2 means a ratio of 0.102.
    if info.get("debtToEquity") is not None:
        out["debt_equity"] = round(info["debtToEquity"] / 100, 3)
    if info.get("trailingPE") is not None:
        out["pe"] = round(info["trailingPE"], 2)

    if currency == "INR":
        for key, col in (("totalRevenue", "revenue"),
                         ("netIncomeToCommon", "pat")):
            if info.get(key) is not None:
                out[col] = round(info[key] / CRORE, 1)
        # Yahoo's figure is annual. Kept under its own name so it survives NSE
        # overwriting `pat` with a quarterly number, and so cash quality has an
        # annual profit to divide into an annual cash flow.
        if info.get("netIncomeToCommon") is not None:
            out["pat_annual"] = round(info["netIncomeToCommon"] / CRORE, 1)
        if info.get("heldPercentInsiders") is not None:
            out["promoter_pct"] = round(info["heldPercentInsiders"] * 100, 2)
        try:
            cf = t.cashflow
            rows = [r for r in cf.index if "operating cash flow" in str(r).lower()]
            if rows and not cf.loc[rows[0]].empty:
                v = cf.loc[rows[0]].iloc[0]
                if v == v:
                    out["cfo"] = round(float(v) / CRORE, 1)
        except Exception:
            pass
        try:
            fin = t.financials
            ebit = [r for r in fin.index if str(r).strip() == "EBIT"]
            eq = info.get("totalStockholderEquity") or \
                info.get("bookValue", 0) * (info.get("sharesOutstanding") or 0)
            debt = info.get("totalDebt") or 0
            if ebit and eq and (eq + debt) > 0:
                out["roce"] = round(
                    100 * float(fin.loc[ebit[0]].iloc[0]) / (eq + debt), 2)
        except Exception:
            pass

    try:
        fin = t.financials
        ebit = [r for r in fin.index if str(r).strip() == "EBIT"]
        inte = [r for r in fin.index if "interest expense" in str(r).lower()]
        if ebit and inte:
            e, i = float(fin.loc[ebit[0]].iloc[0]), float(fin.loc[inte[0]].iloc[0])
            if i and i == i and e == e:
                out["interest_cover"] = round(e / abs(i), 2)
    except Exception:
        pass

    return out, ([f"yahoo({currency})"] if out else [])


def merge(sym: str, info_out: dict | None = None) -> dict:
    """NSE wins on its authoritative fields; Yahoo fills the rest."""
    nse_vals, nse_src = from_nse(sym)
    try:
        y_vals, y_src = from_yahoo(sym, info_out)
    except Exception:
        y_vals, y_src = {}, []

    row = dict(y_vals)
    for k, v in nse_vals.items():
        row[k] = v                       # NSE overrides Yahoo wherever it has data
    row["symbol"] = sym

    row["_nse_abs"] = "revenue" in nse_vals or "pat" in nse_vals
    row["_is_lender"] = any(f in nse_vals for f in LENDER_FIELDS)
    used = []
    if any(k in nse_vals for k in NSE_FIELDS):
        used += nse_src
    if y_vals:
        used += y_src
    row["_sources"] = "; ".join(used) or "none"
    row["_nse_fields"] = sorted(k for k in nse_vals if k in NSE_FIELDS)
    return row


def fetch_rows(sym: str, quarter: str, quarters: int = 6, yahoo_only: bool = False,
               info_out: dict | None = None) -> tuple[list[dict], dict]:
    """Sheet rows for one symbol: the current row first, then prior quarters.

    Returns ([], meta) when no source had anything. `meta` says how many
    fields came back, whether it filed as a lender, and which fields NSE
    supplied.
    """
    r = (dict(from_yahoo(sym, info_out)[0], symbol=sym, _sources="yahoo",
              _nse_fields=[], _nse_abs=False)
         if yahoo_only else merge(sym, info_out))
    r.setdefault("_is_lender", False)

    # Prior quarters carry only revenue and profit -- enough for growth,
    # which is what they are for. Ratios live on the current row.
    history = []
    if not yahoo_only and quarters > 1:
        try:
            for h in nsef.results_history(sym, quarters)[1:]:
                if h.get("revenue") is None:
                    continue
                history.append({
                    "symbol": sym, "quarter": h["quarter"],
                    "period": "quarterly", "revenue": h["revenue"],
                    "pat": h["pat"], "notes": f"nse-history({h['to_date']})",
                })
        except Exception:
            pass
    data_fields = [k for k in r if not k.startswith("_") and k != "symbol"]
    meta = {"fields": len(data_fields), "lender": r.pop("_is_lender", False),
            "nse_fields": r.pop("_nse_fields")}
    if not data_fields:
        return [], meta
    r["quarter"] = quarter
    # NSE results are quarterly; Yahoo's absolute figures are annual.
    # Record which basis this row's revenue/pat sit on.
    r["period"] = "quarterly" if r.pop("_nse_abs", False) else "annual"
    r["notes"] = r.pop("_sources")
    return [r] + history, meta


def default_symbols(existing) -> list[str]:
    """What to fetch when --symbols is not given.

    The symbols already in the sheet, plus every current holding, the watch
    list and the last three months of recorded momentum picks. Using the sheet
    alone meant an empty sheet fetched nothing, so the first run (and the UI's
    Refresh fundamentals) could never fill it -- and every momentum pick read
    "Not fetched".
    """
    from book import portfolio, watching
    from records import momentum_record
    syms = set(existing["symbol"].dropna().astype(str))
    try:
        syms |= {str(h.get("tradingsymbol") or h.get("symbol")).strip().upper()
                 for h in portfolio.load_holdings()
                 if h.get("tradingsymbol") or h.get("symbol")}
    except Exception as exc:  # a broken holdings file should not stop the fetch
        print(f"Holdings not read ({type(exc).__name__}: {exc})")
    try:
        syms |= {s.strip().upper() for s in watching.symbols()}
    except Exception as exc:
        print(f"Watch list not read ({type(exc).__name__}: {exc})")
    try:
        syms |= {s.strip().upper() for s in momentum_record.recent_symbols()}
    except Exception as exc:
        print(f"Momentum picks not read ({type(exc).__name__}: {exc})")
    return sorted(s for s in syms if s)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", default=str(fu.FUNDAMENTALS_PATH))
    ap.add_argument("--symbols", nargs="*", default=None)
    ap.add_argument("--quarters", type=int, default=6,
                    help="quarters of results to fetch per symbol; growth "
                         "needs at least 5 to compute year on year")
    ap.add_argument("--yahoo-only", action="store_true",
                    help="skip NSE (much faster; loses pledge and promoter data)")
    args = ap.parse_args()

    try:
        import yfinance  # noqa: F401
    except ImportError:
        # merge() swallows per-symbol Yahoo errors, so without this check a
        # missing package silently drops ROE, ROCE, debt/equity, P/E and cash
        # flow for every stock.
        raise SystemExit("yfinance is not installed, so Yahoo ratios would be "
                         "skipped for every stock. Run: uv pip install -r "
                         "requirements.txt")

    path = Path(args.path)
    existing = fu.load(path)
    symbols = args.symbols or default_symbols(existing)
    # Fiscal, like NSE's history rows, so the snapshot sorts as the newest.
    quarter = fu.fiscal_quarter(dt.date.today())

    print(f"Fetching fundamentals for {len(symbols)} symbols "
          f"({'Yahoo only' if args.yahoo_only else 'NSE primary, Yahoo fallback'})")
    rows, failed = [], []
    for i, sym in enumerate(symbols, 1):
        kind = sec.classify(sym).kind
        if kind != sec.EQUITY:
            failed.append(f"{sym} ({sec.KIND_LABEL[kind]} -- not an equity, cannot be scored)")
            continue
        try:
            got, meta = fetch_rows(sym, quarter, args.quarters, args.yahoo_only)
            if not got:
                failed.append(f"{sym} (no data from any source)")
                continue
            rows.extend(got)
            print(f"  [{i}/{len(symbols)}] {sym}: {meta['fields']} fields"
                  f"{'  [LENDER]' if meta['lender'] else ''}"
                  f"{'  NSE: ' + ','.join(meta['nse_fields']) if meta['nse_fields'] else ''}")
        except Exception as exc:
            failed.append(f"{sym} ({type(exc).__name__}: {str(exc)[:50]})")

    # Keep two kinds of existing row: anything hand-entered, and any symbol
    # this run did not touch. Rewriting the whole file from a --symbols subset
    # silently deleted the other 33 holdings the first time.
    fetched = {r["symbol"] for r in rows}
    keep = existing
    if not existing.empty:
        auto = existing["notes"].astype(str).str.contains("nse-|yahoo", na=False) \
            if "notes" in existing.columns else False
        is_manual = ~auto if auto is not False else existing["symbol"].notna()
        untouched = ~existing["symbol"].isin(fetched)
        keep = existing[is_manual | untouched]
    manual = keep.dropna(subset=[c for c in fu.COLUMNS
                                 if c not in ("symbol", "quarter", "notes", "period")],
                         how="all")

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        fh.write(fu.TEMPLATE_HELP)
        fh.write("#\n# 'notes' records the source of each row. NSE is authoritative\n"
                 "# for revenue, pat, promoter_pct, pledge_pct and interest_cover.\n")
        w = csv.DictWriter(fh, fieldnames=fu.COLUMNS)
        w.writeheader()
        for _, m in manual.iterrows():
            w.writerow({c: ("" if m.get(c) != m.get(c) else m.get(c, ""))
                        for c in fu.COLUMNS})
        for r in rows:
            w.writerow({c: r.get(c, "") for c in fu.COLUMNS})

    print(f"\nWrote {len(rows)} rows (+{len(manual)} hand-entered kept) to {path}")
    if failed:
        print("\nNot fetched:")
        for f in failed:
            print(f"  {f}")


if __name__ == "__main__":
    main()
