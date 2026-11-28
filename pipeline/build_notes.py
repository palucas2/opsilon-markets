"""Notes générées à partir des chiffres : note de clôture quotidienne, graphique
du jour, analyse FX, revue hebdomadaire. Tout est archivé dans data/archive/
(versionné dans git) puis recopié dans site/data/ à chaque build.
"""
from __future__ import annotations

import shutil
from datetime import date

import numpy as np
import pandas as pd

import config as C
from common import ARCHIVE, OUT, dstr, human_date, r, read_json, series_clean, write_json, zscore_move
from sources import fred, prices

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
YIELD_T = {"^IRX", "^FVX", "^TNX", "^TYX"}


def _fmt(v, d=2):
    if v is None:
        return "n/a"
    s = f"{abs(v):,.{d}f}"
    return ("+" if v >= 0 else "−") + s


def _pct(v, d=2):
    return _fmt(v, d) + "%"


def _movers(df, pairs, d):
    out = []
    for name, t in pairs:
        s = series_clean(df[t]) if t in df else pd.Series(dtype=float)
        s = s[s.index <= d]
        if len(s) < 3:
            continue
        if t in YIELD_T:
            chg = r((s.iloc[-1] - s.iloc[-2]) * 100, 1)   # basis points
            out.append({"name": name, "close": r(s.iloc[-1], 2), "chg": chg, "unit": "bp", "z": zscore_move(s)[1]})
        else:
            mv, z = zscore_move(s)
            out.append({"name": name, "close": r(s.iloc[-1], 4 if s.iloc[-1] < 10 else 2), "chg": mv, "unit": "%", "z": z})
    return out


def build():
    allt = sorted({t for v in C.NOTE_ASSETS.values() for _, t in v} | {t for _, t in C.SECTORS} | set(C.WATCHLIST))
    df = prices(allt, "2y").sort_index()
    spx = series_clean(df.get("^GSPC", pd.Series(dtype=float)))
    if spx.empty:
        return 0
    d = spx.index[-1]
    key = dstr(d)
    sec = {k: _movers(df, v, d) for k, v in C.NOTE_ASSETS.items()}
    sectors = _movers(df, C.SECTORS, d)
    wl = _movers(df, [(t, t) for t in C.WATCHLIST], d)
    wl_valid = [w for w in wl if w["chg"] is not None]
    up = sum(1 for w in wl_valid if w["chg"] > 0.05); down = sum(1 for w in wl_valid if w["chg"] < -0.05)
    gainers = sorted(wl_valid, key=lambda w: -w["chg"])[:5]; losers = sorted(wl_valid, key=lambda w: w["chg"])[:5]

    dgs2 = fred("DGS2", "2024-01-01")
    curve = []
    for name, t in [("3M", "^IRX"), ("2Y", None), ("5Y", "^FVX"), ("10Y", "^TNX"), ("30Y", "^TYX")]:
        if t:
            s = series_clean(df[t]) if t in df else pd.Series(dtype=float)
            s = s[s.index <= d]
        else:
            s = series_clean(dgs2)
        if len(s) > 1:
            curve.append({"tenor": name, "y": r(s.iloc[-1], 3), "chg": r((s.iloc[-1] - s.iloc[-2]) * 100, 1), "prev": r(s.iloc[-2], 3)})

    g = lambda k, n: next((m for m in sec[k] if m["name"] == n), {})
    sp, nq, rut, dji = g("equities", "S&P 500"), g("equities", "Nasdaq 100"), g("equities", "Russell 2000"), g("equities", "Dow Jones")
    vix, vvix = g("volatility", "VIX"), g("volatility", "VVIX")
    dxy, tnx = g("fx", "Dollar index"), g("rates", "US 10Y")
    hyg, gold, wti, btc = g("credit", "High yield (HYG)"), g("commodities", "Gold"), g("commodities", "WTI crude"), g("digital", "Bitcoin")

    # risk score: average of signed z-scores, squashed to [-1, 1]
    comps = [(sp.get("z"), 1), (rut.get("z"), 1), (hyg.get("z"), 1), (vix.get("z"), -1), (gold.get("z"), -0.5)]
    zs = [z * s for z, s in comps if z is not None]
    score = r(np.tanh(np.mean(zs) / 1.5), 2) if zs else 0
    regime = "Risk-on" if score > 0.25 else ("Risk-off" if score < -0.25 else "Neutral")

    s2 = next((c for c in curve if c["tenor"] == "2Y"), None); s10 = next((c for c in curve if c["tenor"] == "10Y"), None)
    steep = r((s10["chg"] - s2["chg"]), 1) if s2 and s10 and s2["chg"] is not None and s10["chg"] is not None else None
    sect_sorted = sorted([s for s in sectors if s["chg"] is not None], key=lambda x: -x["chg"])

    # ---------------- headline + lede
    narrow = sp.get("chg", 0) and sp["chg"] > 0 and down > up
    if narrow:
        head = f"Index gains hide a narrow session: {down} decliners against {up} advancers"
    elif sp.get("chg") is not None and abs(sp["chg"]) >= 1.5:
        head = f"S&P 500 {'jumps' if sp['chg'] > 0 else 'slides'} {abs(sp['chg']):.2f}% as {regime.lower()} flows {'broaden' if (sp['chg'] > 0) == (up > down) else 'split'} across assets"
    elif sect_sorted:
        head = f"{sect_sorted[0]['name']} leads, {sect_sorted[-1]['name'].lower()} lags in a {regime.lower()} session"
    else:
        head = "Markets close mixed"
    lede = (f"The S&P 500 closed {_pct(sp.get('chg'))} and the Nasdaq 100 {_pct(nq.get('chg'))}, with {up} of {len(wl_valid)} watchlist names higher. "
            f"The 10-year yield moved {_fmt(tnx.get('chg'), 1)}bp, the dollar index {_pct(dxy.get('chg'))} and the VIX {_pct(vix.get('chg'))}.")

    take = []
    if narrow or (sp.get("chg") is not None and sp["chg"] < 0 and up > down):
        take.append(f"Breadth and the index disagreed: {up} watchlist names rose and {down} fell while the S&P 500 moved {_pct(sp.get('chg'))}.")
    else:
        take.append(f"Breadth confirmed the index: {up} names up, {down} down, S&P 500 {_pct(sp.get('chg'))}.")
    if steep is not None:
        if (s2["chg"] or 0) * (s10["chg"] or 0) < 0:      # the two ends moved in opposite directions
            kind = "twist" + ("-steepening" if steep > 0 else "-flattening")
        else:
            kind = ("bull" if (s10["chg"] or 0) < 0 else "bear") + ("-steepening" if steep > 0 else "-flattening")
        take.append(f"Treasuries: 2-year {_fmt(s2['chg'], 1)}bp, 10-year {_fmt(s10['chg'], 1)}bp, a {kind} move of {abs(steep):.1f}bp in 2s10s.")
    if dxy.get("chg") is not None:
        take.append(f"The dollar index moved {_pct(dxy['chg'])}" + (f", a {abs(dxy['z']):.1f} standard-deviation day." if dxy.get("z") and abs(dxy["z"]) > 1.5 else "."))
    if vix.get("chg") is not None:
        take.append(f"The VIX closed at {vix.get('close')} ({_pct(vix['chg'])})" + (f" and the VVIX {_pct(vvix.get('chg'))}." if vvix else "."))
    big = sorted([m | {"sec": k} for k, v in sec.items() for m in v if m.get("z") is not None], key=lambda m: -abs(m["z"]))[:3]

    sections = []
    labels = {"equities": "Equities", "rates": "Rates", "credit": "Credit", "fx": "FX", "commodities": "Commodities",
              "volatility": "Volatility", "digital": "Digital assets", "international": "International"}
    for k, lab in labels.items():
        mv = [m for m in sec[k] if m["chg"] is not None]
        if not mv:
            continue
        best = max(mv, key=lambda m: m["chg"]); worst = min(mv, key=lambda m: m["chg"])
        u = mv[0]["unit"]
        b_, w_ = f"{_fmt(best['chg'])}{u}", f"{_fmt(worst['chg'])}{u}"
        if best["chg"] >= 0 and worst["chg"] < 0:
            txt = f"{best['name']} rose the most, {b_}, and {worst['name']} fell the most, {w_}."
        elif worst["chg"] >= 0:
            txt = f"Everything rose: {best['name']} the most, {b_}, and {worst['name']} the least, {w_}."
        else:
            txt = f"Everything fell: {worst['name']} the most, {w_}, and {best['name']} the least, {b_}."
        sections.append({"key": k, "title": lab, "text": txt, "moves": sorted(mv, key=lambda m: -m["chg"])})

    # 1-month correlation snapshot
    corr = None
    try:
        cols = [t for t in ("^GSPC", "TLT", "DX-Y.NYB", "GC=F", "CL=F") if t in df]
        rr = df[cols].ffill().pct_change().iloc[-21:]
        cm = rr.corr()
        corr = {"names": ["S&P 500", "Treasuries", "Dollar", "Gold", "WTI"][:len(cols)], "m": [[r(v, 2) for v in row] for row in cm.values]}
    except Exception:  # noqa: BLE001
        pass

    vol = _vol_block(df, d)
    crypto = _crypto_block(df, d)
    desk = _desk_view(sectors, g, s2, vol, regime, key)

    notes = read_json("notes/index.json", default=[]) or []
    edition = next((n["edition"] for n in notes if n["date"] == key), (max([n["edition"] for n in notes]) + 1) if notes else 1)
    note = {"date": key, "day": DAYS[d.weekday()], "human": human_date(d), "edition": edition, "title": head, "lede": lede,
            "numbers": [{"k": "S&P 500", "v": sp.get("close"), "c": sp.get("chg"), "u": "%"}, {"k": "Nasdaq 100", "v": nq.get("close"), "c": nq.get("chg"), "u": "%"},
                        {"k": "US 10Y yield", "v": tnx.get("close"), "c": tnx.get("chg"), "u": "bp", "suffix": "%"},
                        {"k": "VIX", "v": vix.get("close"), "c": vix.get("chg"), "u": "%"},
                        {"k": "Risk score", "v": score, "label": regime}, {"k": "Breadth", "v": f"{up} / {down}", "label": "up / down"}],
            "takeaways": take, "big": big, "gainers": gainers, "losers": losers, "sectors": sect_sorted, "curve": curve,
            "sections": sections, "corr": corr, "watch": _watch(key), "desk": desk, "vol": vol, "crypto": crypto,
            "method": RISK_METHOD}
    write_json(f"notes/{key}.json", note, base=ARCHIVE)
    notes = [n for n in notes if n["date"] != key] + [{"date": key, "title": head, "edition": edition, "human": human_date(d)}]
    notes.sort(key=lambda n: n["date"], reverse=True)
    write_json("notes/index.json", notes, base=ARCHIVE)

    # ---------------- chart of the day: the section with the most unusual move
    pool = [s for s in sections if any(m.get("z") is not None for m in s["moves"])]
    if pool:
        pick = max(pool, key=lambda s: max(abs(m["z"]) for m in s["moves"] if m.get("z") is not None))
        top = max([m for m in pick["moves"] if m.get("z") is not None], key=lambda m: abs(m["z"]))
        cotd = {"date": key, "human": human_date(d), "title": f"{pick['title']}", "moves": pick["moves"],
                "what": pick["text"], "why": f"{top['name']} moved {_fmt(top['chg'])}{top['unit']}, {abs(top['z']):.1f} standard deviations from its average daily move over the past year, the most unusual move in the close note.",
                "note": head}
        write_json(f"cotd/{key}.json", cotd, base=ARCHIVE)
        ci = [c for c in (read_json("cotd/index.json", default=[]) or []) if c["date"] != key] + [{"date": key, "title": cotd["title"], "human": cotd["human"], "top": top["name"]}]
        ci.sort(key=lambda c: c["date"], reverse=True)
        write_json("cotd/index.json", ci, base=ARCHIVE)

    _fx_note(key, d)
    _weekly(key, d, df)
    _publish()
    return 1


RISK_METHOD = ("Risk score: the average of today's z-scores (the move divided by its usual size over the past year) for the S&P 500, "
               "the Russell 2000 and high yield (HYG), minus the VIX and half of gold, squashed between −1 and +1. "
               "Above +0.25 reads risk-on, below −0.25 risk-off.")

CYCLICALS = ["Cons. discretionary", "Financials", "Industrials", "Materials", "Energy"]
DEFENSIVES = ["Cons. staples", "Utilities", "Health care"]


def _s(df, t, d):
    s = series_clean(df[t]) if t in df else pd.Series(dtype=float)
    return s[s.index <= d]


def _pctile(s, v, n=252):
    h = s.iloc[-n:].dropna()
    return r((h < v).mean() * 100, 0) if len(h) > 20 and v is not None else None


def _vol_block(df, d):
    """Volatility: VIX term structure, vol of vol, tail demand and rates vol, with a reading of each."""
    lv = {k: _s(df, t, d) for k, t in [("vix", "^VIX"), ("v9", "^VIX9D"), ("v3", "^VIX3M"), ("vvix", "^VVIX"), ("move", "^MOVE"), ("skew", "^SKEW")]}
    last = {k: (float(v.iloc[-1]) if len(v) else None) for k, v in lv.items()}
    vix, v9, v3, vvix, move, skew = (last[k] for k in ("vix", "v9", "v3", "vvix", "move", "skew"))
    if vix is None:
        return None
    m, txt = [], []
    p = _pctile(lv["vix"], vix)
    m.append({"k": "VIX", "v": r(vix, 2), "sub": f"{p:.0f}th percentile, 1 year" if p is not None else ""})
    if v3:
        ts = vix / v3
        m.append({"k": "VIX / VIX3M", "v": r(ts, 2), "sub": "inverted" if ts > 1 else ("flat" if ts > 0.92 else "contango")})
        if ts > 1:
            txt.append(f"The VIX curve is inverted (VIX {vix:.2f} above VIX3M {v3:.2f}): protection for the next month costs more than for the next three, which is how stress looks.")
        elif ts > 0.92:
            txt.append(f"The VIX curve is almost flat (ratio {ts:.2f}): hedging demand is building but has not tipped into stress.")
        else:
            txt.append(f"The VIX curve is in contango (ratio {ts:.2f}): a calm regime, near-term protection is cheap against later months.")
    if v9:
        r9 = v9 / vix
        m.append({"k": "VIX9D / VIX", "v": r(r9, 2), "sub": "event risk priced" if r9 > 1.05 else "no near-term event premium"})
        if r9 > 1.05:
            txt.append(f"Nine-day vol sits {(r9 - 1) * 100:.0f}% above the VIX: the market is paying for a specific event in the next week or two.")
    if vvix:
        pv = _pctile(lv["vvix"], vvix)
        m.append({"k": "VVIX", "v": r(vvix, 1), "sub": f"{pv:.0f}th percentile, 1 year" if pv is not None else f"{vvix / vix:.1f}× the VIX"})
        if pv is not None and pv >= 80:
            txt.append(f"The VVIX is in its {pv:.0f}th percentile: options on the VIX are expensive, traders are buying convexity against a spike rather than outright puts.")
    if skew:
        ps = _pctile(lv["skew"], skew)
        m.append({"k": "SKEW", "v": r(skew, 1), "sub": f"{ps:.0f}th percentile, 1 year" if ps is not None else ""})
        if skew > 150:
            txt.append(f"SKEW at {skew:.0f}: far out-of-the-money puts are bid, tail hedging is heavy even if the VIX looks contained.")
    if move:
        pm = _pctile(lv["move"], move)
        m.append({"k": "MOVE", "v": r(move, 1), "sub": f"{pm:.0f}th percentile, 1 year" if pm is not None else "Treasury option vol"})
        if pm is not None and p is not None and abs(pm - p) >= 30:
            hi = "rates" if pm > p else "equity"
            txt.append(f"{hi.capitalize()} volatility is the stretched one: MOVE in its {pm:.0f}th percentile against the VIX in its {p:.0f}th, so the stress sits in {'bonds' if hi == 'rates' else 'stocks'}.")
    return {"metrics": m, "text": txt}


def _crypto_block(df, d):
    """Bitcoin, ether and solana over a day, a week and a month, the ETH/BTC ratio, realised vol and the link to the Nasdaq."""
    btc, eth, sol = (_s(df, t, d + pd.Timedelta(days=1)) for t in ("BTC-USD", "ETH-USD", "SOL-USD"))
    if len(btc) < 40:
        return None

    def ch(s, days):
        if len(s) < 2:
            return None
        past = s[s.index <= s.index[-1] - pd.Timedelta(days=days)]
        return r((s.iloc[-1] / past.iloc[-1] - 1) * 100, 2) if len(past) else None
    rows = [{"name": n, "close": r(s.iloc[-1], 2), "d1": ch(s, 1), "w1": ch(s, 7), "m1": ch(s, 30)} for n, s in (("Bitcoin", btc), ("Ether", eth), ("Solana", sol)) if len(s) > 30]
    rv = r(btc.pct_change().iloc[-30:].std() * np.sqrt(365) * 100, 1)
    eb = (eth / btc).dropna() if len(eth) else pd.Series(dtype=float)
    eb30 = ch(eb, 30)
    ndx = _s(df, "^NDX", d)
    j = pd.concat([btc.pct_change(), ndx.pct_change()], axis=1, join="inner").dropna().iloc[-30:]
    corr = r(j.corr().iloc[0, 1], 2) if len(j) > 15 else None
    txt = []
    b = rows[0]
    txt.append(f"Bitcoin closed at {b['close']:,.0f}, {_pct(b['d1'])} on the day, {_pct(b['w1'])} on the week and {_pct(b['m1'])} over a month; 30-day realised vol {rv:.0f}% annualised.")
    if eb30 is not None:
        txt.append(f"ETH/BTC {'rose' if eb30 >= 0 else 'fell'} {abs(eb30):.1f}% over the month: {'risk appetite is moving out along the curve, into alts' if eb30 > 3 else ('money is consolidating in bitcoin, the defensive end of crypto' if eb30 < -3 else 'no clear rotation between bitcoin and the rest')}.")
    if corr is not None:
        txt.append(f"The 30-day correlation of bitcoin with the Nasdaq 100 is {corr:+.2f}: " + ("crypto is trading as a high-beta tech proxy, macro drives it." if corr > 0.5 else ("crypto is moving on its own flows." if abs(corr) < 0.2 else "a loose link to equities.")))
    return {"rows": rows, "rv30": rv, "ethbtc_m1": eb30, "corr_ndx": corr, "text": txt}


def _desk_view(sectors, g, s2, vol, regime, key):
    """A desk reading of the session, top-down: rates and the Fed, rotation, credit, gold, then volatility."""
    out = []
    sp, hyg, lqd, gold, dxy, tnx, cu = (g("equities", "S&P 500"), g("credit", "High yield (HYG)"), g("credit", "Investment grade (LQD)"),
                                        g("commodities", "Gold"), g("fx", "Dollar index"), g("rates", "US 10Y"), g("commodities", "Copper"))
    # central banks: the 2-year is the market's read of the Fed path
    fed = next((b for b in C.CENTRAL_BANKS if b["key"] == "fed"), None)
    nxt = next((m for m in (fed or {}).get("meetings", []) if m > key), None)
    if s2 and s2.get("chg") is not None:
        days = (date.fromisoformat(nxt) - date.fromisoformat(key)).days if nxt else None
        lean = "hawkish" if s2["chg"] > 2 else ("dovish" if s2["chg"] < -2 else "unchanged")
        out.append({"k": "Fed path", "t": f"The 2-year moved {_fmt(s2['chg'], 1)}bp, a {lean} read of the Fed path" + (f" with the next FOMC in {days} days." if days is not None else ".")})
    # rotation
    by = {x["name"]: x["chg"] for x in sectors if x["chg"] is not None}
    cyc = [by[k] for k in CYCLICALS if k in by]; dfn = [by[k] for k in DEFENSIVES if k in by]
    if cyc and dfn:
        gap = np.mean(cyc) - np.mean(dfn)
        tech = by.get("Technology")
        t = (f"Cyclicals {'beat' if gap > 0 else 'lagged'} defensives by {abs(gap):.2f} points"
             + (": the market is buying growth." if gap > 0.4 else (": a defensive tilt, investors are paying for safety." if gap < -0.4 else ", no real rotation."))
             + (f" Technology {_pct(tech)} against the S&P 500 {_pct(sp.get('chg'))}." if tech is not None and sp.get("chg") is not None else ""))
        out.append({"k": "Rotation", "t": t})
    # credit
    if hyg.get("chg") is not None and sp.get("chg") is not None:
        conf = (hyg["chg"] > 0) == (sp["chg"] > 0)
        t = f"High yield {_pct(hyg['chg'])} against stocks {_pct(sp['chg'])}: " + ("credit confirms the equity move." if conf else "credit does not confirm the equity move, the less noisy market disagrees.")
        if lqd.get("chg") is not None:
            t += f" HYG minus LQD {_fmt(hyg['chg'] - lqd['chg'])} points, " + ("spreads tightening." if hyg["chg"] - lqd["chg"] > 0.1 else ("spreads widening." if hyg["chg"] - lqd["chg"] < -0.1 else "spreads steady."))
        out.append({"k": "Credit", "t": t})
    # gold
    if gold.get("chg") is not None:
        gu = gold["chg"] > 0; du = (dxy.get("chg") or 0) > 0; yu = (tnx.get("chg") or 0) > 0
        if gu and du:
            why = "gold and the dollar rose together, a haven bid rather than a currency trade."
        elif gu and not yu:
            why = "gold rose as yields fell, the real-rate channel at work."
        elif gu:
            why = "gold rose despite higher yields: demand that is not about rates (central banks, hedging)."
        elif regime == "Risk-on":
            why = "gold fell in a risk-on session, hedges being sold."
        else:
            why = "gold fell" + (" with a firmer dollar." if du else ".")
        t = f"Gold {_pct(gold['chg'])}: {why}"
        if cu.get("chg") is not None:
            cg = cu["chg"] - gold["chg"]
            t += f" Copper/gold {_fmt(cg)} points, " + ("a pro-growth signal." if cg > 0.5 else ("a growth scare signal." if cg < -0.5 else "neutral on growth."))
        out.append({"k": "Gold", "t": t})
    if vol and vol.get("text"):
        out.append({"k": "Volatility", "t": vol["text"][0]})
    return out


def _watch(key):
    """Upcoming items from the calendar file, if it exists."""
    cal = read_json("calendar.json", base=OUT, default={}) or {}
    ev = [e for e in cal.get("events", []) if e["date"] > key and e.get("imp") == "High"][:6]
    return [{"date": e["date"], "title": e["title"], "type": e["type"]} for e in ev]


def _fx_note(key, d):
    fx = read_json("fx.json", base=OUT, default=None)
    if not fx:
        return
    mv = fx["moves"]; pairs = {p["key"]: p for p in fx["pairs"]}
    dxy = mv.get("dxy", {})
    cands = [(k, m) for k, m in mv.items() if k != "dxy" and m.get("z") is not None]
    if not cands:
        return
    k1, m1 = max(cands, key=lambda x: abs(x[1]["z"]))
    rates = fx.get("rates", {})
    title = f"Dollar index {'rises' if (dxy.get('d1') or 0) >= 0 else 'falls'} {abs(dxy.get('d1') or 0):.2f}% as {pairs[k1]['name']} makes the session's biggest move"
    paras = [
        f"The dollar index closed at {dxy.get('last')}, {_pct(dxy.get('d1'))} on the day, {_pct(dxy.get('w1'))} on the week and {_pct(dxy.get('ytd'))} this year.",
        f"{pairs[k1]['name']} moved {_pct(m1['d1'])}, a z-score of {m1['z']:+.2f} against its daily moves over the past year.",
    ]
    us = rates.get("USD", {}).get("rate")
    diffs = []
    for k, p in pairs.items():
        c = p.get("ccy")
        if c and c in rates and us is not None:
            diffs.append((c, r(us - rates[c]["rate"], 2), mv[k].get("m1"), p["name"]))
    if diffs:
        w = max(diffs, key=lambda x: abs(x[1] or 0))
        paras.append(f"The widest gap between US and foreign three-month rates is against the {w[0]}: {w[1]:+.2f} percentage points in favour of the dollar." if w[1] >= 0 else f"The widest gap between US and foreign three-month rates is against the {w[0]}: {abs(w[1]):.2f} percentage points in favour of the {w[0]}.")
    em = [(pairs[k]["name"], m["d1"]) for k, m in mv.items() if pairs[k]["group"] == "em" and m.get("d1") is not None]
    if em:
        e1 = max(em, key=lambda x: abs(x[1]))
        paras.append(f"Among emerging-market pairs, {e1[0]} moved the most, {_pct(e1[1])}.")
    note = {"date": key, "human": human_date(d), "day": DAYS[d.weekday()], "title": title, "lede": paras[0] + " " + paras[1], "paras": paras,
            "table": [{"name": pairs[k]["name"], **m} for k, m in mv.items()], "diffs": [{"ccy": a, "diff": b, "m1": c, "pair": dd} for a, b, c, dd in diffs]}
    write_json(f"fxnotes/{key}.json", note, base=ARCHIVE)
    idx = [n for n in (read_json("fxnotes/index.json", default=[]) or []) if n["date"] != key] + [{"date": key, "title": title, "human": human_date(d), "lede": note["lede"]}]
    idx.sort(key=lambda n: n["date"], reverse=True)
    write_json("fxnotes/index.json", idx, base=ARCHIVE)


def _weekly(key, d, df):
    """On the last session of a week, write a weekly review into the research library."""
    nxt = d + pd.offsets.BDay(1)
    if nxt.isocalendar()[1] == d.isocalendar()[1] and d.weekday() != 4:
        return
    rows = []
    for k, pairs in C.NOTE_ASSETS.items():
        for name, t in pairs:
            s = series_clean(df[t]) if t in df else pd.Series(dtype=float)
            s = s[s.index <= d]
            wk = s[s.index <= d - pd.Timedelta(days=7)]
            if len(s) and len(wk):
                chg = (s.iloc[-1] - wk.iloc[-1]) * 100 if t in YIELD_T else (s.iloc[-1] / wk.iloc[-1] - 1) * 100
                rows.append({"group": k, "name": name, "close": r(s.iloc[-1], 2), "chg": r(chg, 2), "unit": "bp" if t in YIELD_T else "%"})
    if not rows:
        return
    eq = [x for x in rows if x["group"] in ("equities", "international") and x["unit"] == "%"]
    best = max(eq, key=lambda x: x["chg"]); worst = min(eq, key=lambda x: x["chg"])
    title = f"Week to {human_date(d)}: {best['name']} {_pct(best['chg'])}, {worst['name']} {_pct(worst['chg'])}"
    rep = {"id": f"weekly-{key}", "date": key, "human": human_date(d), "kind": "Weekly review", "topics": ["Equities", "Rates", "FX", "Commodities"],
           "title": title, "summary": f"Every major asset over the week, from the {human_date(d - pd.Timedelta(days=7))} close.", "rows": rows}
    write_json(f"research/{rep['id']}.json", rep, base=ARCHIVE)
    idx = [x for x in (read_json("research/index.json", default=[]) or []) if x["id"] != rep["id"]] + [{k: rep[k] for k in ("id", "date", "human", "kind", "topics", "title", "summary")}]
    idx.sort(key=lambda x: x["date"], reverse=True)
    write_json("research/index.json", idx, base=ARCHIVE)


def _publish():
    """Copy archived notes into the served data folder."""
    for sub in ("notes", "cotd", "fxnotes", "research"):
        src = ARCHIVE / sub
        if src.exists():
            dst = OUT / sub
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
