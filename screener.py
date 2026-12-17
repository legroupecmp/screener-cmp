#!/usr/bin/env python3
"""Screener small caps - 2 onglets sur la même page.

Onglet 1 : Mid Candle Breakout
  J1 (gros volume) -> consolidation à volume bas -> cassure du haut du J1.
Onglet 2 : First Red Day
  Liste de surveillance : 3 jours de clôtures en hausse avec +200 % sur 3 jours.
  Dès qu'un jour clôture sous l'ouverture de la veille : "First Red Day a déjà eu lieu".

Mise à jour chaque soir après la clôture (GitHub Actions).
"""
import html, json, sys
from datetime import datetime, timezone
from pathlib import Path
import pandas as pd
import yfinance as yf
from yfinance import EquityQuery

# ======================= ONGLET 1 : MID CANDLE BREAKOUT =========================
MIN_MOVE_PCT      = 50          # J1 : hausse minimale en %
MIN_VOLUME_J1     = 40_000_000  # J1 : volume minimum (actions)
# Bourses acceptées (cotation minimale) : NYSE, NYSE American, NYSE Arca, Nasdaq (3 segments), Cboe BZX
# (les marchés OTC / Pink sont exclus)
MCB_EXCHANGES     = ["NYQ", "ASE", "PCX", "NMS", "NCM", "NGM", "BTS"]
MIN_PRICE         = 0.50        # J1 : clôture minimum ($) - sinon le titre est ignoré
VOLUME_RATIO      = 10          # consolidation : volume <= volume J1 / 10
RUN_MAX_DAYS      = 2           # le "J1" peut compter 1 ou 2 jours de gros volume
CONSOL_MAX_DAYS   = 5           # consolidation de 1 à 5 jours maximum
CONSOL_MIN_LEVEL  = 0.40        # clôture >= 40 % de la plage (bas->haut) du J1
KEEP_DAYS         = 14          # jours calendaires de suivi

# Titres à suivre à la main : {"TICKER": "date du J1 AAAA-MM-JJ"}
MANUAL_WATCH = {
    "XLAB": "2026-10-16",
}

# ========================= ONGLET 2 : FIRST RED DAY ============================
FRD_RUN_DAYS      = 3           # nombre de jours consécutifs de clôtures en hausse
FRD_MIN_GAIN_PCT  = 200         # gain minimum sur ces jours (clôture vs clôture avant la course)
FRD_MAX_MARKET_CAP= 500_000_000 # small cap : capitalisation max ($)
FRD_MIN_PRICE     = 1.0         # clôture minimum ($)
FRD_MIN_VOLUME    = 10_000_000  # volume minimum (actions)
FRD_KEEP_DAYS     = 10          # jours calendaires de suivi

# Titres à ajouter à la main à la liste : {"TICKER": "date d'entrée AAAA-MM-JJ"}
MANUAL_FRD = {}
# ================================================================================

ROOT = Path(__file__).parent
STATE = ROOT / "state.json"
OUT = ROOT / "docs" / "index.html"


# ================================ DONNÉES ======================================
def bars(symbol):
    h = yf.Ticker(symbol).history(period="2mo", interval="1d", auto_adjust=False)
    return h.dropna(subset=["Close"])


def batch_history(symbols, period="1mo"):
    """Historique journalier de plusieurs titres, par paquets de 100."""
    out = {}
    syms = list(dict.fromkeys(symbols))
    for k in range(0, len(syms), 100):
        chunk = syms[k:k + 100]
        try:
            df = yf.download(chunk, period=period, interval="1d", auto_adjust=False,
                             group_by="ticker", progress=False, threads=True)
        except Exception as ex:
            print("Téléchargement échoué :", ex, file=sys.stderr)
            continue
        for s in chunk:
            try:
                d = df[s] if isinstance(df.columns, pd.MultiIndex) else df
                d = d.dropna(subset=["Close"])
                if len(d):
                    out[s] = d[["Open", "High", "Low", "Close", "Volume"]]
            except Exception:
                pass
    return out


# ============================ MID CANDLE BREAKOUT ==============================
def find_j1_today():
    """Small caps du jour qui respectent les critères J1 (screener Yahoo)."""
    q = EquityQuery("and", [
        EquityQuery("is-in", ["exchange"] + MCB_EXCHANGES),
        EquityQuery("gt", ["percentchange", MIN_MOVE_PCT]),
        EquityQuery("gt", ["dayvolume", MIN_VOLUME_J1]),
        EquityQuery("gt", ["intradayprice", MIN_PRICE]),
    ])
    res = yf.screen(q, size=250, sortField="percentchange", sortAsc=False)
    return [r["symbol"] for r in res.get("quotes", [])]


def analyze(h, added):
    """Analyse un titre à partir de son historique journalier.
    Retourne un dict avec 'status' parmi : run, consol, cassure, invalide, ignore."""
    dates = [d.strftime("%Y-%m-%d") for d in h.index]
    rows = list(h.itertuples(index=False))
    n = len(rows)
    eligible = [i for i, d in enumerate(dates) if d <= added]
    if not eligible or eligible[-1] == 0:
        return None
    ia = eligible[-1]
    a, prev = rows[ia], rows[ia - 1]
    move = (a.Close / prev.Close - 1) * 100
    res = {"anchor_date": dates[ia], "move": move, "j1_vol": int(a.Volume),
           "status": "invalide", "why": "", "consol_days": 0}
    if a.Close < MIN_PRICE or move < MIN_MOVE_PCT or a.Volume < MIN_VOLUME_J1:
        res.update(status="ignore", why="J1 ne respecte pas les critères")
        return res

    # --- le "run" : J1 + éventuellement un 2e jour vert à gros volume ---
    run, maxvol, i = [ia], a.Volume, ia + 1
    while len(run) < RUN_MAX_DAYS and i < n:
        r = rows[i]
        if r.Close > r.Open and r.Volume > maxvol / VOLUME_RATIO:
            run.append(i)
            maxvol = max(maxvol, r.Volume)
            i += 1
        else:
            break
    low = min(rows[j].Low for j in run)
    high = max(rows[j].High for j in run)
    thr = maxvol / VOLUME_RATIO
    floor = low + CONSOL_MIN_LEVEL * (high - low)
    res.update({"run_days": len(run), "run_end": dates[run[-1]], "j1_vol": int(maxvol),
                "run_low": float(low), "run_high": float(high),
                "mid": float((low + high) / 2), "floor": float(floor)})

    # --- jours suivants ---
    consol = []
    for j in range(i, n):
        r = rows[j]
        if r.Volume <= thr and floor <= r.Close <= high:
            consol.append(j)
            if len(consol) > CONSOL_MAX_DAYS:
                res["why"] = f"consolidation trop longue (> {CONSOL_MAX_DAYS} jours)"
                return res
            continue
        if r.Close > high and consol:
            res.update(status="cassure", break_date=dates[j], break_vol=int(r.Volume),
                       break_close=float(r.Close), consol_days=len(consol),
                       consol_high=float(max(rows[k].High for k in consol)),
                       consol_vol=int(max(rows[k].Volume for k in consol)))
            return res
        if r.Volume > thr:
            res["why"] = f"{dates[j]} : volume {r.Volume/1e6:.1f} M > J1/{VOLUME_RATIO} ({thr/1e6:.1f} M)"
        elif r.Close < floor:
            res["why"] = f"{dates[j]} : clôture {r.Close:.2f} $ sous {CONSOL_MIN_LEVEL:.0%} de la plage J1 ({floor:.2f} $)"
        else:
            res["why"] = f"{dates[j]} : cassure sans consolidation"
        return res

    if consol:
        last = rows[consol[-1]]
        res.update(status="consol", consol_days=len(consol),
                   consol_high=float(max(rows[k].High for k in consol)),
                   consol_vol=int(max(rows[k].Volume for k in consol)),
                   last_close=float(last.Close), last_date=dates[consol[-1]])
    else:
        res.update(status="run", last_close=float(rows[run[-1]].Close), last_date=dates[run[-1]])
    return res


# ================================ FIRST RED DAY ================================
def find_frd_candidates():
    """Small caps du jour : en hausse, prix et volume minimum (screener Yahoo)."""
    syms = []
    for off in range(0, 1000, 250):
        q = EquityQuery("and", [
            EquityQuery("eq", ["region", "us"]),
            EquityQuery("gt", ["percentchange", 0]),
            EquityQuery("lt", ["intradaymarketcap", FRD_MAX_MARKET_CAP]),
            EquityQuery("gte", ["intradayprice", FRD_MIN_PRICE]),
            EquityQuery("gte", ["dayvolume", FRD_MIN_VOLUME]),
        ])
        res = yf.screen(q, offset=off, size=250, sortField="percentchange", sortAsc=False)
        quotes = res.get("quotes", [])
        syms += [r["symbol"] for r in quotes]
        if len(quotes) < 250:
            break
    return syms


def frd_gain_at(rows, i):
    """Gain en % sur FRD_RUN_DAYS jours si le titre respecte les critères au jour i, sinon None."""
    n = FRD_RUN_DAYS
    if i < n:
        return None
    c = [rows[k].Close for k in range(i - n, i + 1)]
    if not all(c[k + 1] > c[k] for k in range(n)):
        return None                       # pas n clôtures consécutives en hausse
    gain = (c[-1] / c[0] - 1) * 100
    if gain < FRD_MIN_GAIN_PCT:
        return None
    if rows[i].Close < FRD_MIN_PRICE or rows[i].Volume < FRD_MIN_VOLUME:
        return None
    return gain


def frd_qualify_last(h):
    rows = list(h.itertuples(index=False))
    i = len(rows) - 1
    g = frd_gain_at(rows, i)
    if g is None:
        return None
    return {"date": h.index[i].strftime("%Y-%m-%d"), "gain": g}


def analyze_frd(h, added):
    """Suit un titre de la liste depuis sa date d'entrée.
    status : 'new' (entré aujourd'hui), 'watch' (en surveillance) ou 'frd' (First Red Day déjà eu lieu)."""
    dates = [d.strftime("%Y-%m-%d") for d in h.index]
    rows = list(h.itertuples(index=False))
    n = len(rows)
    if added not in dates:
        return None
    ia = dates.index(added)
    if ia < FRD_RUN_DAYS:
        return None
    gain = (rows[ia].Close / rows[ia - FRD_RUN_DAYS].Close - 1) * 100
    start = ia - FRD_RUN_DAYS + 1
    res = {"added": added, "gain": gain, "entry_close": float(rows[ia].Close)}

    # premier jour après l'entrée qui clôture sous l'ouverture de la veille
    for d in range(ia + 1, n):
        if rows[d].Close < rows[d - 1].Open:
            peak = max(r.High for r in rows[start:d])
            res.update(status="frd", frd_date=dates[d], frd_close=float(rows[d].Close),
                       prev_open=float(rows[d - 1].Open), peak=float(peak),
                       drop=(rows[d].Close / peak - 1) * 100, frd_vol=int(rows[d].Volume),
                       is_today=(d == n - 1))
            return res

    last = rows[-1]
    peak = max(r.High for r in rows[start:])
    res.update(status="new" if ia == n - 1 else "watch", last_close=float(last.Close),
               day_pct=(last.Close / rows[-2].Close - 1) * 100, vol=int(last.Volume),
               peak=float(peak), from_peak=(last.Close / peak - 1) * 100, days=n - 1 - ia)
    return res


# ================================== PIPELINE ===================================
def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"watch": []}


def run_mcb(state, today):
    known = {w["symbol"] for w in state["watch"]}
    for s, d in MANUAL_WATCH.items():
        if s not in known:
            state["watch"].append({"symbol": s, "added": d})
            known.add(s)
    try:
        for s in find_j1_today():
            if s not in known:
                state["watch"].append({"symbol": s, "added": today})
                known.add(s)
    except Exception as ex:
        print("Screener Yahoo indisponible (MCB) :", ex, file=sys.stderr)

    groups = {"cassure": [], "consol": [], "run": [], "invalide": []}
    keep = []
    for w in state["watch"]:
        age = (datetime.fromisoformat(today) - datetime.fromisoformat(w["added"])).days
        if age > KEEP_DAYS:
            continue
        try:
            e = analyze(bars(w["symbol"]), w["added"])
        except Exception as ex:
            print("Erreur", w["symbol"], ex, file=sys.stderr)
            keep.append(w)
            continue
        if e and e["status"] == "ignore":
            continue  # pas gardé dans la watchlist
        keep.append(w)
        if e:
            e["symbol"] = w["symbol"]
            groups[e["status"]].append(e)
    state["watch"] = keep
    return groups


def run_frd(state, today):
    frd = state.setdefault("frd_watch", [])
    known = {w["symbol"] for w in frd}
    for s, d in MANUAL_FRD.items():
        if s not in known:
            frd.append({"symbol": s, "added": d})
            known.add(s)
    cands = []
    try:
        cands = find_frd_candidates()
    except Exception as ex:
        print("Screener Yahoo indisponible (FRD) :", ex, file=sys.stderr)

    hist = batch_history(cands + [w["symbol"] for w in frd])
    for s in cands:                       # nouveaux entrants du jour
        if s in known or s not in hist:
            continue
        q = frd_qualify_last(hist[s])
        if q:
            frd.append({"symbol": s, "added": q["date"]})
            known.add(s)

    groups = {"new": [], "watch": [], "frd": []}
    keep = []
    for w in frd:
        age = (datetime.fromisoformat(today) - datetime.fromisoformat(w["added"])).days
        if age > FRD_KEEP_DAYS:
            continue
        keep.append(w)
        h = hist.get(w["symbol"])
        if h is None:
            continue
        e = analyze_frd(h, w["added"])
        if e:
            e["symbol"] = w["symbol"]
            groups[e["status"]].append(e)
    state["frd_watch"] = keep
    return groups


def run():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    state = load_state()
    mcb = run_mcb(state, today)
    try:
        frd = run_frd(state, today)
    except Exception as ex:
        print("Onglet First Red Day en erreur :", ex, file=sys.stderr)
        frd = {"new": [], "watch": [], "frd": []}
    state["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    STATE.write_text(json.dumps(state, indent=1))
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(page(mcb, frd, state["updated"]))
    print("MCB", {k: len(v) for k, v in mcb.items()}, "| FRD", {k: len(v) for k, v in frd.items()})


# ================================== HTML =======================================
# Thème Groupe CMP : fond blanc cassé bleuté, noir bleuté, accent bleu vif. Cormorant Garamond + DM Sans.
# Aucun vert ni or. Rouge #C4553D seulement pour le baissier / les erreurs.
LOGO_DATA_URI = "data:image/png;base64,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"

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
         '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
         '<link href="https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,500;0,600;1,500&'
         'family=DM+Sans:wght@400;500;700&display=swap" rel="stylesheet">')

CSS = """
:root{--navy:#0A1020;--navy2:#141C36;--accent:#2457F5;--accent-l:#7FA2FF;--silver:#AEB7C6;--line:#DDE3EE;
--bg:#F5F7FB;--alt:#E8ECF5;--ink:#0F1626;--sec:#4B566B;--red:#C4553D;--logo:#284F95}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 'DM Sans',system-ui,sans-serif}
.top{background:var(--bg);border-bottom:1px solid var(--line);padding:0 32px;height:58px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.brand{font:600 23px 'Cormorant Garamond',Georgia,serif;color:var(--navy)}
.brand b{color:var(--logo);font-weight:600}
.brand small{font:500 10.5px 'DM Sans',sans-serif;letter-spacing:.2em;color:var(--sec);margin-left:14px;text-transform:uppercase}
.sync{font-size:12px;color:var(--sec);white-space:nowrap}
.sync:before{content:"";display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--accent);margin-right:7px}
nav.tabs{background:#fff;border-bottom:1px solid var(--line);padding:0 26px;display:flex;gap:4px;overflow-x:auto}
.tab{background:none;border:0;border-bottom:2px solid transparent;color:var(--sec);font:700 12px 'DM Sans',sans-serif;letter-spacing:.14em;text-transform:uppercase;padding:20px 18px 16px;cursor:pointer;white-space:nowrap}
.tab:hover{color:var(--navy)}
.tab.on{color:var(--navy);border-bottom-color:var(--accent)}
.badge{display:inline-block;min-width:20px;padding:1px 7px;margin-left:8px;border-radius:10px;background:var(--alt);color:var(--sec);font-size:11px;letter-spacing:0}
.tab.on .badge{background:var(--navy);color:#fff}
.hero{position:relative;overflow:hidden;background:var(--navy);border-bottom:4px solid var(--accent)}
.hero:before{content:"";position:absolute;top:0;right:0;bottom:0;width:44%;background:var(--navy2)}
.hero .in{position:relative;max-width:1180px;margin:0 auto;padding:44px 32px 46px;display:flex;align-items:center;justify-content:space-between;gap:24px}
.kicker{font:500 11px 'DM Sans',sans-serif;letter-spacing:.24em;text-transform:uppercase;color:var(--accent-l)}
.rule{width:160px;height:1px;background:var(--accent-l);opacity:.7;margin:12px 0 22px}
h1{font:500 56px/1.02 'Cormorant Garamond',Georgia,serif;margin:0;color:var(--bg)}
h1 em{display:block;font-style:italic;font-weight:500;color:var(--accent-l)}
.lead{color:var(--silver);margin:18px 0 0;max-width:560px}
.motif{flex:none;width:240px;height:156px}
.body{max-width:1180px;margin:0 auto;padding:28px 32px 10px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;margin-bottom:18px}
.stat,.card{background:#fff;border:1px solid var(--line);border-radius:12px;box-shadow:0 1px 8px rgba(10,16,32,.05)}
.stat{padding:18px 20px;border-top:3px solid var(--accent)}
.stat .k{font:700 11px 'DM Sans',sans-serif;letter-spacing:.14em;text-transform:uppercase;color:var(--accent)}
.stat .v{font:500 38px/1.15 'Cormorant Garamond',Georgia,serif;color:var(--navy);margin:2px 0}
.stat .v.up{color:var(--accent)}.stat .v.dn{color:var(--red)}
.stat .s{font-size:12px;color:var(--sec)}
.card{padding:22px 24px;margin-bottom:18px}
.card h2{font:700 12px 'DM Sans',sans-serif;letter-spacing:.16em;text-transform:uppercase;color:var(--accent);margin:0 0 4px}
.hint{color:var(--sec);font-size:13px;margin:0 0 14px}
.crit{font-size:13px;color:var(--sec);line-height:1.75}
.crit b{color:var(--navy)}
.wrap{overflow-x:auto;margin-top:10px;border:1px solid var(--line);border-radius:10px}
table{border-collapse:collapse;width:100%;font-size:14px;white-space:nowrap}
th,td{padding:10px 14px;text-align:left;border-bottom:1px solid var(--line)}
th{background:var(--navy);color:#fff;font:700 11px 'DM Sans',sans-serif;text-transform:uppercase;letter-spacing:.12em;border-bottom:0}
tr:last-child td{border-bottom:0}
tr:nth-child(odd) td{background:var(--alt)}
a{color:var(--accent);font-weight:700;text-decoration:none}
a:hover{text-decoration:underline}
.up{color:var(--accent)}.dn{color:var(--red)}
.empty{color:var(--sec);text-align:center;padding:20px 0}
tr.sig td{background:#E1E9FE}tr.red td{background:#F6E5E0}
.why{color:var(--sec);white-space:normal}
footer.foot{max-width:1180px;margin:14px auto 0;padding:20px 32px 38px;border-top:1px solid var(--silver);display:flex;align-items:center;gap:18px}
footer.foot img{height:58px;width:auto;display:block}
footer.foot p{margin:0;font-size:12px;color:var(--sec)}
@media(max-width:640px){.top,nav.tabs{padding-left:16px;padding-right:16px}.hero .in{padding:30px 16px 32px}.hero:before{display:none}.motif{display:none}h1{font-size:40px}.body{padding:20px 16px 6px}.card{padding:18px 16px}.sync{display:none}footer.foot{padding:18px 16px 30px}}
"""

MOTIF_MCB = ('<svg class="motif" viewBox="0 0 240 156" aria-hidden="true">'
  '<line x1="8" y1="38" x2="232" y2="38" stroke="#7FA2FF" stroke-width="1" stroke-dasharray="4 4" opacity=".7"/>'
  '<g stroke="#7FA2FF" stroke-width="2"><line x1="30" y1="22" x2="30" y2="146"/><line x1="76" y1="62" x2="76" y2="104"/>'
  '<line x1="106" y1="66" x2="106" y2="100"/><line x1="136" y1="64" x2="136" y2="102"/><line x1="206" y1="6" x2="206" y2="70"/></g>'
  '<rect x="18" y="38" width="24" height="96" fill="#2457F5"/>'
  '<rect x="66" y="74" width="20" height="22" fill="#AEB7C6"/><rect x="96" y="76" width="20" height="18" fill="#AEB7C6"/>'
  '<rect x="126" y="74" width="20" height="20" fill="#AEB7C6"/>'
  '<rect x="194" y="14" width="24" height="52" fill="#7FA2FF"/></svg>')

MOTIF_FRD = ('<svg class="motif" viewBox="0 0 240 156" aria-hidden="true">'
  '<g stroke="#7FA2FF" stroke-width="2"><line x1="34" y1="92" x2="34" y2="146"/><line x1="86" y1="56" x2="86" y2="120"/>'
  '<line x1="138" y1="12" x2="138" y2="82"/><line x1="190" y1="30" x2="190" y2="110"/></g>'
  '<rect x="24" y="104" width="20" height="34" fill="#2457F5"/><rect x="76" y="70" width="20" height="40" fill="#2457F5"/>'
  '<rect x="128" y="24" width="20" height="46" fill="#7FA2FF"/>'
  '<rect x="180" y="44" width="20" height="56" fill="#C4553D"/></svg>')


def hero(tail, line1, line2, lead, motif):
    return (f'<div class="hero"><div class="in"><div>'
            f'<div class="kicker">Groupe CMP &nbsp;·&nbsp; Screener &nbsp;·&nbsp; {tail}</div><div class="rule"></div>'
            f'<h1>{line1}<em>{line2}</em></h1><p class="lead">{lead}</p></div>{motif}</div></div>')


JS = """
(function(){var t=document.querySelectorAll('.tab'),p=document.querySelectorAll('.panel');
function show(id){t.forEach(function(b){b.classList.toggle('on',b.dataset.t===id)});
p.forEach(function(s){s.hidden=s.id!==id});try{history.replaceState(null,'','#'+id)}catch(e){}}
t.forEach(function(b){b.addEventListener('click',function(){show(b.dataset.t)})});
var h='';try{h=(location.hash||'').slice(1)}catch(e){}
if(h==='frd'||h==='mcb')show(h);})();
"""


def vol(v):
    return f"{v/1e6:,.1f} M"


def link(sym):
    s = html.escape(sym)
    return f'<a href="https://finance.yahoo.com/quote/{s}" target="_blank" rel="noopener">{s}</a>'


def pct(v):
    cls = "up" if v >= 0 else "dn"
    return f"<span class='{cls}'>{v:+.1f} %</span>"


def table(head, rows_html):
    body = "".join(rows_html) or f'<tr><td colspan="{len(head)}" class="empty">Aucun titre</td></tr>'
    th = "".join(f"<th>{h}</th>" for h in head)
    return f'<div class="wrap"><table><tr>{th}</tr>{body}</table></div>'


def card(title, hint, inner):
    h = f'<p class="hint">{hint}</p>' if hint else ""
    return f'<div class="card"><h2>{title}</h2>{h}{inner}</div>'


def stats(items):
    out = "".join(f'<div class="stat"><div class="k">{k}</div><div class="v {c}">{v}</div>'
                  f'<div class="s">{s}</div></div>' for k, v, s, c in items)
    return f'<div class="stats">{out}</div>'


def panel_mcb(g):
    cass = [f"<tr class='sig'><td>{link(e['symbol'])}</td><td>{e['anchor_date']}</td>"
            f"<td class='up'>{e['move']:+.0f} %</td><td>{vol(e['j1_vol'])}</td>"
            f"<td>{e['consol_days']}</td><td>{vol(e['consol_vol'])}</td>"
            f"<td>{e['break_date']}</td><td>${e['break_close']:.2f}</td><td>{vol(e['break_vol'])}</td>"
            f"<td>${e['consol_high']:.2f} / ${e['run_high']:.2f}</td></tr>"
            for e in sorted(g["cassure"], key=lambda x: x["break_date"], reverse=True)]
    cons = [f"<tr><td>{link(e['symbol'])}</td><td>{e['anchor_date']}</td>"
            f"<td class='up'>{e['move']:+.0f} %</td><td>{vol(e['j1_vol'])}</td>"
            f"<td>{e['consol_days']}</td><td>{vol(e['consol_vol'])} ({e['j1_vol']/max(e['consol_vol'],1):.0f}x moins)</td>"
            f"<td>${e['last_close']:.2f}</td><td>${e['mid']:.2f}</td>"
            f"<td>${e['consol_high']:.2f}</td><td>${e['run_high']:.2f}</td></tr>"
            for e in sorted(g["consol"], key=lambda x: x["anchor_date"], reverse=True)]
    runs = [f"<tr><td>{link(e['symbol'])}</td><td>{e['anchor_date']}</td>"
            f"<td class='up'>{e['move']:+.0f} %</td><td>{vol(e['j1_vol'])}</td>"
            f"<td>{e['run_days']}</td><td>${e['last_close']:.2f}</td>"
            f"<td>${e['mid']:.2f}</td><td>${e['run_high']:.2f}</td></tr>"
            for e in sorted(g["run"], key=lambda x: x["anchor_date"], reverse=True)]
    inv = [f"<tr><td>{link(e['symbol'])}</td><td>{e['anchor_date']}</td>"
           f"<td class='why'>{html.escape(e['why'])}</td></tr>"
           for e in sorted(g["invalide"], key=lambda x: x["anchor_date"], reverse=True)]
    crit = (f"<div class='crit'><b>J1</b> : coté NYSE / Nasdaq, prix ≥ {MIN_PRICE:g} $, "
            f"hausse ≥ {MIN_MOVE_PCT} %, volume ≥ {MIN_VOLUME_J1/1e6:g} M (1 à {RUN_MAX_DAYS} jours)<br>"
            f"<b>Consolidation</b> : 1 à {CONSOL_MAX_DAYS} jours, volume ≤ J1 / {VOLUME_RATIO}, clôtures entre "
            f"{CONSOL_MIN_LEVEL:.0%} de la plage du J1 et son plus haut<br>"
            f"<b>Cassure</b> : clôture au-dessus du plus haut du J1</div>")
    return (
        hero("Mid Candle Breakout", "Mid Candle", "Breakout",
             "Small caps : J1 à gros volume, consolidation à volume bas, cassure du haut du J1", MOTIF_MCB)
        + '<div class="body">'
        + stats([("En consolidation", len(g["consol"]), "à surveiller demain", ""),
                 ("Cassures récentes", len(g["cassure"]), "clôture au-dessus du haut du J1", "up" if g["cassure"] else ""),
                 ("Nouveaux J1", len(g["run"]), "en attente de consolidation", ""),
                 ("Invalidés", len(g["invalide"]), "consolidation échouée", "")])
        + card("Critères", "", crit)
        + card("En consolidation : à surveiller demain",
               "C'est ici que tu prépares ta cassure + retest sur 30 minutes. Niveaux : plafond de consolidation, puis plus haut du J1.",
               table(["Ticker", "J1", "Move J1", "Vol J1", "Jours conso", "Vol conso max", "Dernière clôture",
                      "Milieu J1", "Plafond conso", "Haut J1"], cons))
        + card("Cassures récentes", "Clôture au-dessus du plus haut du J1 après la consolidation.",
               table(["Ticker", "J1", "Move J1", "Vol J1", "Jours conso", "Vol conso max", "Date cassure",
                      "Clôture", "Vol cassure", "Plafond conso / Haut J1"], cass))
        + card("Nouveaux J1", "En attente de consolidation.",
               table(["Ticker", "J1", "Move J1", "Vol J1", "Jours gros vol", "Dernière clôture", "Milieu J1", "Haut J1"], runs))
        + card("Invalidés", "", table(["Ticker", "J1", "Raison"], inv))
        + '</div>')


def panel_frd(g):
    new = [f"<tr class='sig'><td>{link(e['symbol'])}</td><td>{e['added']}</td>"
           f"<td class='up'>{e['gain']:+.0f} %</td><td>${e['last_close']:.2f}</td>"
           f"<td>{pct(e['day_pct'])}</td><td>{vol(e['vol'])}</td><td>${e['peak']:.2f}</td></tr>"
           for e in sorted(g["new"], key=lambda x: x["gain"], reverse=True)]
    watch = [f"<tr><td>{link(e['symbol'])}</td><td>{e['added']}</td>"
             f"<td class='up'>{e['gain']:+.0f} %</td><td>${e['last_close']:.2f}</td>"
             f"<td>{pct(e['day_pct'])}</td><td>{vol(e['vol'])}</td><td>${e['peak']:.2f}</td>"
             f"<td>{pct(e['from_peak'])}</td><td>{e['days']}</td></tr>"
             for e in sorted(g["watch"], key=lambda x: x["added"], reverse=True)]
    done = [f"<tr class='{'red' if e['is_today'] else ''}'><td>{link(e['symbol'])}</td><td>{e['added']}</td>"
            f"<td class='up'>{e['gain']:+.0f} %</td><td>{e['frd_date']}</td>"
            f"<td>${e['frd_close']:.2f}</td><td>${e['prev_open']:.2f}</td><td>${e['peak']:.2f}</td>"
            f"<td>{pct(e['drop'])}</td><td>{vol(e['frd_vol'])}</td></tr>"
            for e in sorted(g["frd"], key=lambda x: x["frd_date"], reverse=True)]
    today_frd = sum(1 for e in g["frd"] if e["is_today"])
    crit = (f"<div class='crit'><b>Entrée dans la liste</b> : small cap &lt; {FRD_MAX_MARKET_CAP/1e6:g} M$, "
            f"clôture ≥ {FRD_MIN_PRICE:g} $, volume ≥ {FRD_MIN_VOLUME/1e6:g} M, clôture au-dessus de la veille, "
            f"{FRD_RUN_DAYS} jours consécutifs de clôtures en hausse et ≥ {FRD_MIN_GAIN_PCT} % de gain sur {FRD_RUN_DAYS} jours<br>"
            f"<b>First Red Day</b> : un jour clôture sous l'ouverture de la veille</div>")
    gl = f"Gain {FRD_RUN_DAYS} j"
    return (
        hero("First Red Day", "First Red", "Day",
             f"Small caps : course de {FRD_RUN_DAYS} jours (+{FRD_MIN_GAIN_PCT} %), puis premier jour sous l'ouverture de la veille", MOTIF_FRD)
        + '<div class="body">'
        + stats([("Nouveaux candidats", len(g["new"]), "entrés aujourd'hui", "up" if g["new"] else ""),
                 ("En surveillance", len(g["watch"]), "pas encore de First Red Day", ""),
                 ("FRD aujourd'hui", today_frd, "premier jour rouge ce soir", "dn" if today_frd else ""),
                 ("FRD déjà eu lieu", len(g["frd"]), "sur les derniers jours", "")])
        + card("Critères", "", crit)
        + card("Nouveaux candidats du jour", "Titres qui viennent d'entrer dans la liste de surveillance aujourd'hui.",
               table(["Ticker", "Entré le", gl, "Clôture", "Jour", "Volume", "Haut de la course"], new))
        + card("Surveillance en cours", "Aucun First Red Day depuis leur entrée dans la liste.",
               table(["Ticker", "Entré le", gl, "Dernière clôture", "Jour", "Volume", "Haut de la course",
                      "Vs le haut", "Jours"], watch))
        + card("First Red Day déjà eu lieu", "Les lignes en rouge sont celles dont le First Red Day s'est produit aujourd'hui.",
               table(["Ticker", "Entré le", gl, "Date FRD", "Clôture FRD", "Ouverture veille", "Haut de la course",
                      "Recul vs le haut", "Volume FRD"], done))
        + '</div>')


def page(mcb, frd, updated):
    upd = datetime.fromisoformat(updated).strftime("%Y-%m-%d %H:%M UTC")
    return f"""<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>CMP Screener</title>
{FONTS}<style>{CSS}</style></head><body>
<header class="top"><div class="brand">Groupe <b>CMP</b><small>Screener · Small caps</small></div>
<div class="sync">Mis à jour {upd}</div></header>
<nav class="tabs" role="tablist">
<button class="tab on" data-t="mcb">Mid Candle Breakout<span class="badge">{len(mcb['consol'])}</span></button>
<button class="tab" data-t="frd">First Red Day<span class="badge">{len(frd['new']) + len(frd['watch'])}</span></button>
</nav>
<section id="mcb" class="panel">{panel_mcb(mcb)}</section>
<section id="frd" class="panel" hidden>{panel_frd(frd)}</section>
<footer class="foot"><img src="{LOGO_DATA_URI}" alt="Groupe C.M.P">
<p>Outil à visée éducative uniquement — ne constitue pas une recommandation d'investissement.</p></footer>
<script>{JS}</script>
</body></html>"""


if __name__ == "__main__":
    run()
