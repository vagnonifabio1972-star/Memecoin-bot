#!/usr/bin/env python3
"""
Paper trading LIVE (solo soldi finti, NESSUN ordine reale, nessun broker) per Fabio Vagnoni.
Bot cooperanti (stessi ruoli di trade-bot-sim/bots.py):
  DataFeed     -> barre 1h reali (Yahoo Finance; prezzo crypto di riserva da Coinbase)
  Scanner      -> breakout su barre 1h chiuse (bots.Scanner + bots.add_indicators)
  RiskManager  -> stop iniziale 2xATR(14) con distanza minima, breakeven, trailing mai abbassato
  ExitManager  -> vendite a scaglioni (bots.ExitManager)
  Accountant   -> cassa unica 400 EUR, commissioni 1 EUR/ordine, slippage, stima tasse 26%
Recupero: se il computer è stato sospeso, ogni ciclo rielabora le barre 1h chiuse perse (catch_up).
Uso:  python paper.py --once     (un ciclo)   |   python paper.py --loop   (ciclo ogni INTERVAL s)
"""
import json, os, sys, time, fcntl, logging, argparse, traceback
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import numpy as np, pandas as pd, requests
import yfinance as yf
from bots import add_indicators, Scanner, ExitManager, FEE, TAX

BASE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(BASE, "state.json")
PIDFILE = os.path.join(BASE, "paper.pid")
LOCKFILE = os.path.join(BASE, "paper.lock")
LOG = os.path.join(BASE, "logs", "paper.log")
LAST_RUN = os.path.join(BASE, "last_run.txt")
ROME = ZoneInfo("Europe/Rome")

INTERVAL = 15 * 60          # secondi tra un ciclo e l'altro
EQUITY_KEEP_DAYS = 30       # lo storico equity non serve al report: si tengono circa 30 giorni
CAPITAL = 400.0
MAX_OUTLAY = 100.0          # max 100 EUR per operazione, commissione d'acquisto inclusa (99 investiti + 1)
MIN_OUTLAY = 50.0           # sotto questa cifra di cassa libera non si apre
MAX_POS = 4
TF = "1h"; HIST = "60d"
N_HIGH = 20; N_SMA = 50     # breakout: chiusura = massimo delle ultime 20 barre 1h e sopra media 50 barre 1h
ATR_MULT = 2.0
CATCHUP_DAYS = 7            # recupero barre perse: finestra massima in giorni
STALE_MIN = 90              # un dato più vecchio di 90 min durante l'orario di mercato = ciclo saltato
DAILY_LOSS_LIMIT_EUR = 12.0  # blocco giornaliero: equity -12 EUR o più rispetto all'inizio del giorno (ora italiana) -> niente nuovi ingressi fino al giorno dopo

UNIVERSE = {
    "BTC-EUR": dict(cat="crypto", ccy="EUR", mkt="24/7", cb="BTC-EUR"),
    "ETH-EUR": dict(cat="crypto", ccy="EUR", mkt="24/7", cb="ETH-EUR"),
    "SOL-EUR": dict(cat="crypto", ccy="EUR", mkt="24/7", cb="SOL-EUR"),
    "AAPL": dict(cat="azioni", ccy="USD", mkt="US"),
    "NVDA": dict(cat="azioni", ccy="USD", mkt="US"),
    "MSFT": dict(cat="azioni", ccy="USD", mkt="US"),
    "AMZN": dict(cat="azioni", ccy="USD", mkt="US"),
    "TSLA": dict(cat="azioni", ccy="USD", mkt="US"),
    "VWCE.DE": dict(cat="etf", ccy="EUR", mkt="XETRA"),
    "SXRV.DE": dict(cat="etf", ccy="EUR", mkt="XETRA"),
    "IS3N.DE": dict(cat="etf", ccy="EUR", mkt="XETRA"),
}
CAT = {
    "crypto": dict(slip=0.0025, min_stop=0.04, levels=((0.10, 0.50), (0.20, 0.25))),
    "azioni": dict(slip=0.0010, min_stop=0.03, levels=((0.10, 0.50), (0.20, 0.25))),
    "etf":    dict(slip=0.0010, min_stop=0.02, levels=((0.05, 0.50), (0.10, 0.25))),
}
# ultimo 25%: nessun obiettivo, esce solo con lo stop (trailing)

log = logging.getLogger("paper")

def now_utc(): return datetime.now(timezone.utc)
def iso(dt): return dt.astimezone(ROME).isoformat(timespec="seconds")

def gap_seconds(s, t):
    """Secondi dall'ultimo ciclo salvato. None se non c'è ancora un ciclo."""
    last = s.get("last_cycle")
    if not last: return None
    try: prev = datetime.fromisoformat(last)
    except Exception: return None
    if prev.tzinfo is None: prev = prev.replace(tzinfo=ROME)
    return (t - prev.astimezone(timezone.utc)).total_seconds()

def trim_equity(s, t):
    """Lascia gli ultimi EQUITY_KEEP_DAYS giorni. Ordini, chiuse e `daily` restano: il report li usa."""
    cutoff = (t.astimezone(ROME) - timedelta(days=EQUITY_KEEP_DAYS)).date().isoformat()
    s["equity"] = [x for x in s.get("equity") or [] if str(x.get("time", ""))[:10] >= cutoff]

# ---------------------------------------------------------------- stato
def new_state():
    return dict(created=iso(now_utc()), capital=CAPITAL, cash=CAPITAL, fees=0.0, positions=[],
                closed=[], orders=[], equity=[], last_bar={}, cycles=0, last_cycle=None, errors=[])

def load_state():
    if os.path.exists(STATE):
        with open(STATE) as f: return json.load(f)
    return new_state()

def save_state(s):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f: json.dump(s, f, indent=1, default=str)
    os.replace(tmp, STATE)

# ---------------------------------------------------------------- orari di mercato
def market_open(mkt, t):
    if mkt == "24/7": return True
    if mkt == "US":
        l = t.astimezone(ZoneInfo("America/New_York"))
        o, c = l.replace(hour=9, minute=30, second=0, microsecond=0), l.replace(hour=16, minute=0, second=0, microsecond=0)
    else:
        l = t.astimezone(ZoneInfo("Europe/Berlin"))
        o, c = l.replace(hour=9, minute=0, second=0, microsecond=0), l.replace(hour=17, minute=30, second=0, microsecond=0)
    return l.weekday() < 5 and o <= l < c     # festività: gestite dal controllo "dato vecchio"

# ---------------------------------------------------------------- DataFeed
def fetch_bars(tk):
    """Barre 1h da Yahoo Finance. Fino a 3 tentativi con attesa: un 429 o un dato vuoto a volte è temporaneo."""
    delay = 2.0
    last = None
    for attempt in range(1, 4):
        try:
            df = yf.download(tk, period=HIST, interval=TF, progress=False, auto_adjust=True, multi_level_index=False)
            if df is None or getattr(df, "empty", True):
                raise RuntimeError("nessun dato")
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df = df[["Open", "High", "Low", "Close"]].dropna()
            if df.empty:
                raise RuntimeError("nessun dato")
            df.index = pd.to_datetime(df.index, utc=True)
            return df
        except Exception as e:
            last = e
            if attempt == 3:
                break
            log.warning("%s: lettura barre fallita (%s), nuovo tentativo tra %.0f s", tk, e, delay)
            time.sleep(delay)
            delay *= 2
    raise last

def coinbase_spot(pair):
    r = requests.get(f"https://api.coinbase.com/v2/prices/{pair}/spot", timeout=15)
    r.raise_for_status(); return float(r.json()["data"]["amount"])

def get_quote(tk, info, t):
    """-> dict(bars_closed (con indicatori), price, price_time) oppure solleva eccezione"""
    df = fetch_bars(tk)
    last_start = df.index[-1]
    price, ptime = float(df.Close.iloc[-1]), last_start
    closed = df[df.index + pd.Timedelta(hours=1) <= t]        # solo barre 1h completate per i segnali
    if info["mkt"] == "24/7":
        try:   # Coinbase come controllo/aggiornamento del prezzo spot
            cb = coinbase_spot(info["cb"])
            if abs(cb / price - 1) < 0.05: price, ptime = cb, t
            else: log.warning("%s: Coinbase %.2f vs Yahoo %.2f troppo diversi, uso Yahoo", tk, cb, price)
        except Exception as e:
            log.info("%s: Coinbase non disponibile (%s), uso Yahoo", tk, e)
    if len(closed) < N_SMA + 5: raise RuntimeError("storico insufficiente")
    ind = add_indicators(closed)
    ind["hh20"] = ind.Close.rolling(N_HIGH).max(); ind["sma50"] = ind.Close.rolling(N_SMA).mean()
    return dict(bars=ind, price=price, ptime=ptime)

# ---------------------------------------------------------------- RiskManager (live)
class LiveRisk:
    def stop_dist(self, price, atr, cat):
        return max(ATR_MULT * atr, CAT[cat]["min_stop"] * price)
    def initial_stop(self, entry, atr, cat):
        return entry - self.stop_dist(entry, atr, cat)
    def update(self, p, last_close, atr):
        """aggiorna sulla chiusura di una barra 1h completata; lo stop non scende mai"""
        p["highest"] = max(p["highest"], last_close)
        if p["first_partial"]:
            be = p["entry"] + 2 * FEE * p["fx_entry"] / max(p["qty"], 1e-12)   # pareggio: entrata + commissioni (valuta del titolo)
            trail = p["highest"] - self.stop_dist(p["highest"], atr, p["cat"])
            p["stop"] = max(p["stop"], be, trail)

# ---------------------------------------------------------------- Accountant (live)
class LiveAccountant:
    def __init__(self, s): self.s = s
    def order(self, side, p, qty, px_native, fx, reason, t, recovered=False):
        eur = qty * px_native / fx
        o = dict(time=iso(t), side=side, ticker=p["ticker"], cat=p["cat"], qty=qty, price=px_native,
                 ccy=p["ccy"], fx=fx, eur=round(eur, 4), fee=FEE, reason=reason, pos_id=p["id"])
        if recovered: o["recupero"] = True
        self.s["orders"].append(o); self.s["fees"] += FEE
        return eur

def eur_value(p, price, fx): return p["qty"] * price / fx

# ---------------------------------------------------------------- uscite / ingressi (comuni a ciclo live e recupero)
def exits(s, acct, p, f, t, low, high, stop_ref, tgt_ref, suffix=""):
    """Stop prima degli obiettivi (prudenziale). Live: low=high=prezzo corrente. Recupero: minimo/massimo della barra.
       stop_ref = prezzo di esecuzione dello stop; tgt_ref(obiettivo) = prezzo di esecuzione di un obiettivo."""
    tk, events, slip, rec = p["ticker"], [], CAT[p["cat"]]["slip"], bool(suffix)
    if low <= p["stop"]:
        px = stop_ref * (1 - slip); qty = p["qty"]
        reason = ("stop iniziale" if not p["first_partial"] else "stop a pareggio/trailing") + suffix
        eur = acct.order("SELL", p, qty, px, f, reason, t, rec)
        s["cash"] += eur - FEE; p["cash_out"] += eur; p["fees"] += FEE; p["qty"] = 0.0
        events.append(f"VENDITA {tk} tutto @ {px:.4f} ({reason})")
    else:
        while p["t_done"] < len(p["targets"]) and high >= p["targets"][p["t_done"]][0]:
            tgt, share = p["targets"][p["t_done"]]
            qty = min(p["qty0"] * share, p["qty"]); px = tgt_ref(tgt) * (1 - slip)
            reason = f"obiettivo {p['t_done']+1} (+{CAT[p['cat']]['levels'][p['t_done']][0]*100:.0f}%)" + suffix
            eur = acct.order("SELL", p, qty, px, f, reason, t, rec)
            s["cash"] += eur - FEE; p["cash_out"] += eur; p["fees"] += FEE; p["qty"] -= qty
            p["t_done"] += 1
            if not p["first_partial"]:
                p["first_partial"] = True
                be = p["entry"] + 2 * FEE * p["fx_entry"] / max(p["qty"], 1e-12)
                p["stop"] = max(p["stop"], be)
            events.append(f"VENDITA {tk} {share*100:.0f}% @ {px:.4f} ({reason}); stop ora {p['stop']:.4f}")
    if p["qty"] <= 1e-12:
        p["exit_time"] = iso(t)
        pnl = p["cash_out"] - p["cash_in"] - p["fees"]
        p["pnl_eur"] = round(pnl, 4); p["pnl_pct"] = round(pnl / p["cash_in"] * 100, 2)
        s["closed"].append(p); s["positions"].remove(p)
    return events

def open_position(s, acct, risk, tk, row, bar_iso, ref_price, f, t, ptime, outlay, suffix=""):
    """Apre una posizione (soldi finti). ref_price = prezzo corrente (live) o chiusura della barra (recupero). None se lo stop è già sotto."""
    info = UNIVERSE[tk]; cat = info["cat"]; slip = CAT[cat]["slip"]
    px = ref_price * (1 + slip); atr = float(row.atr14)
    stop = risk.initial_stop(px, atr, cat)
    if ref_price <= stop: return None
    strength = float(row.Close / row.sma50 - 1)
    eur_in = outlay - FEE; qty = eur_in * f / px
    p = dict(id=f"{tk}-{t.strftime('%Y%m%d%H%M')}", ticker=tk, cat=cat, ccy=info["ccy"], entry_time=iso(t),
             entry_bar=bar_iso, last_bar=bar_iso, entry=px, fx_entry=f, qty0=qty, qty=qty,
             atr0=atr, stop=stop, stop0=stop, highest=float(row.Close),
             targets=[(px * (1 + g), sh) for g, sh in CAT[cat]["levels"]], t_done=0, first_partial=False,
             cash_in=eur_in, cash_out=0.0, fees=FEE, last_price=ref_price, last_price_time=iso(ptime),
             signal=f"breakout: chiusura 1h {row.Close:.4f} = massimo {N_HIGH} barre, {strength*100:+.2f}% sopra media {N_SMA}" + suffix)
    if suffix: p["recupero"] = True
    acct.order("BUY", p, qty, px, f, p["signal"], t, bool(suffix))
    s["cash"] -= eur_in + FEE; s["positions"].append(p)
    return (f"ACQUISTO {tk} {eur_in:.2f} EUR @ {px:.4f} {info['ccy']}, stop {stop:.4f} "
            f"({(1-stop/px)*100:.1f}% sotto), obiettivi {', '.join(f'{x[0]:.4f}' for x in p['targets'])}"
            + (f" [{suffix.strip()}, barra {iso(t)[:16]}]" if suffix else ""))

# ---------------------------------------------------------------- limite di perdita giornaliera (blocco giornaliero)
def rome_day(t):
    # una barra che FINISCE esattamente a mezzanotte (italiana) appartiene al giorno che si chiude
    return (t.astimezone(ROME) - timedelta(microseconds=1)).date().isoformat()

def equity_marked(s, fx):
    """equity = cassa + posizioni valutate all'ultimo prezzo (commissioni già pagate incluse nella cassa)"""
    return s["cash"] + sum(eur_value(p, p["last_price"], (fx if fx else p["fx_entry"]) if p["ccy"] == "USD" else 1.0)
                           for p in s["positions"])

def daily_check(s, t, equity, suffix=""):
    """Registra l'equity di inizio giorno (giorno di calendario italiano di t) e attiva il blocco giornaliero se
       l'equity è scesa di almeno DAILY_LOSS_LIMIT_EUR sotto quella di inizio giorno. -> True se i nuovi ingressi sono bloccati.
       Il blocco vale solo per il giorno in cui è scattato; il giorno dopo riparte libero. Le posizioni aperte restano gestite normalmente."""
    day = rome_day(t); d = s.get("daily")
    if d is None or day > d["day"]:
        if d is not None and d.get("blocked"):
            log.info("fine del blocco giornaliero del %s: nuovo giorno %s%s", d["day"], day, suffix)
        # inizio giornata = ultima equity registrata del giorno precedente (se c'è), altrimenti l'equity attuale
        if d is not None and d.get("equity") is not None:
            start_eq = d["equity"]
        else:   # prima attivazione: ultima equity registrata in un giorno precedente, se c'è
            prev = [x["equity"] for x in s.get("equity", []) if x["time"][:10] < day]
            start_eq = prev[-1] if prev else equity
        d = dict(day=day, start_time=iso(t), start_equity=round(start_eq, 4), blocked=False, blocked_at=None,
                 limit_eur=DAILY_LOSS_LIMIT_EUR, equity=round(equity, 4), loss=0.0, min_equity=round(equity, 4))
        s["daily"] = d
        log.info("nuovo giorno %s: equity di inizio giornata %.2f EUR (limite perdita giornaliera %.0f EUR)%s",
                 day, start_eq, DAILY_LOSS_LIMIT_EUR, suffix)
    elif day < d["day"]:
        return False                                   # barra più vecchia del giorno registrato: non tocca il giorno corrente
    loss = d["start_equity"] - equity
    d["equity"] = round(equity, 4); d["loss"] = round(loss, 4)
    d["min_equity"] = round(min(d.get("min_equity", equity), equity), 4)
    if not d["blocked"] and loss >= DAILY_LOSS_LIMIT_EUR - 1e-9:
        d["blocked"] = True; d["blocked_at"] = iso(t); d["blocked_equity"] = round(equity, 4)
        log.warning("BLOCCO GIORNALIERO %s alle %s%s: equity %.2f EUR, %.2f EUR sotto l'inizio giornata (%.2f EUR), limite %.0f EUR "
                    "-> nessun nuovo acquisto fino al giorno successivo; le posizioni aperte restano gestite (stop, vendite a scaglioni, trailing)",
                    day, iso(t)[11:16], suffix, equity, loss, d["start_equity"], DAILY_LOSS_LIMIT_EUR)
    return bool(d["blocked"])

def daily_blocked_now(s, t):
    d = s.get("daily")
    return bool(d and d.get("blocked") and d["day"] == rome_day(t))

# ---------------------------------------------------------------- recupero barre perse
def catch_up(s, quotes, fx_at, tradable, t):
    """Se il computer è stato fermo (sospeso), rielabora in ordine cronologico le barre 1h chiuse perse dall'ultima elaborata,
       come se il bot fosse stato acceso: stop sul minimo della barra, obiettivi sul massimo (stesso barra: vale lo stop),
       trailing sulla chiusura, ingressi sulla chiusura (+ slippage). Barre solo in orario di mercato, finestra max CATCHUP_DAYS.
       L'ultima barra chiusa, se il titolo è negoziabile ora, resta al normale ciclo live (ingresso al prezzo corrente)."""
    risk, acct, scanner = LiveRisk(), LiveAccountant(s), Scanner(mode="breakout")
    cutoff = pd.Timestamp(t - timedelta(days=CATCHUP_DAYS))
    items = []
    for tk, q in quotes.items():
        lb0 = s["last_bar"].get(tk)
        if not lb0: continue
        bars = q["bars"]; latest = bars.index[-1]
        new = bars[bars.index > pd.Timestamp(lb0)]
        if new[new.index < latest].empty: continue           # nessuna barra persa: ciclo normale
        for idx, row in new.iterrows():
            if idx < cutoff or not market_open(UNIVERSE[tk]["mkt"], idx.to_pydatetime()): continue
            items.append((idx + pd.Timedelta(hours=1), tk, idx, row, idx < latest or not tradable(tk)))
    if not items: return []
    items.sort(key=lambda x: (x[0], x[1]))
    events, nexit, nentry = [], 0, 0
    def fx_mark(tb):
        f = fx_at(tb)
        return f if f else s.get("fx_last")
    # equity di inizio giornata per il giorno (italiano) della prima barra recuperata
    daily_check(s, items[0][0].to_pydatetime(), equity_marked(s, fx_mark(items[0][0].to_pydatetime())), " (recupero)")
    i = 0
    while i < len(items):
        end = items[i][0]; group = []
        while i < len(items) and items[i][0] == end: group.append(items[i]); i += 1
        tb = end.to_pydatetime(); f_at = None
        exited = set()
        for _, tk, idx, row, entry_ok in group:                  # 1) uscite e trailing sulle posizioni aperte
            f = fx_at(tb) if UNIVERSE[tk]["ccy"] == "USD" else 1.0
            for p in [p for p in s["positions"] if p["ticker"] == tk and pd.Timestamp(p["last_bar"]) < idx]:
                if idx >= pd.Timestamp(p["entry_time"]):         # barra interamente dopo l'acquisto
                    stop_ref = min(p["stop"], float(row.Open))   # gap sotto lo stop: si vende all'apertura
                    ev = exits(s, acct, p, f, tb, float(row.Low), float(row.High), stop_ref, lambda tg: tg, " (recupero)")
                    events += ev; nexit += len(ev)
                    if p not in s["positions"]: exited.add(tk); continue
                risk.update(p, float(row.Close), float(row.atr14)); p["last_bar"] = idx.isoformat()
                p["last_price"] = float(row.Close); p["last_price_time"] = iso(tb)
        blocked = daily_check(s, tb, equity_marked(s, fx_mark(tb)), " (recupero)")   # dopo uscite e prezzi, prima degli ingressi
        cands = []
        for _, tk, idx, row, entry_ok in group:                  # 2) ingressi sulla chiusura della barra
            if not entry_ok or tk in exited or any(p["ticker"] == tk for p in s["positions"]): continue
            if scanner.signal(tk, row, 0): cands.append((float(row.Close / row.sma50 - 1), tk, idx, row))
        cands.sort(key=lambda c: c[0], reverse=True)
        if blocked and cands:
            for _, tk, idx, row in cands:
                log.info("  ingresso %s NON eseguito (recupero, barra %s): blocco giornaliero attivo per il %s",
                         tk, iso(tb)[:16], s["daily"]["day"])
            cands = []
        for strength, tk, idx, row in cands:
            if len(s["positions"]) >= MAX_POS: break
            outlay = min(MAX_OUTLAY, s["cash"])
            if outlay < MIN_OUTLAY: break
            f = fx_at(tb) if UNIVERSE[tk]["ccy"] == "USD" else 1.0
            ev = open_position(s, acct, risk, tk, row, idx.isoformat(), float(row.Close), f, tb, tb, outlay, " (recupero)")
            if ev: events.append(ev); nentry += 1
    for tk in {x[1] for x in items}:                             # ultima barra con ingressi valutati
        done = [x[2] for x in items if x[1] == tk and x[4]]
        if done: s["last_bar"][tk] = max(done).isoformat()
    log.info("recupero barre perse: %d barre elaborate su %d titoli, %d operazioni di uscita, %d ingressi",
             len(items), len({x[1] for x in items}), nexit, nentry)
    return events

# ---------------------------------------------------------------- ciclo
def cycle(s):
    t = now_utc()
    s["cycles"] += 1
    risk, acct = LiveRisk(), LiveAccountant(s)
    scanner = Scanner(mode="breakout")
    fx, fxdf = None, None
    try:
        fxdf = fetch_bars("EURUSD=X"); fx = float(fxdf.Close.iloc[-1])
        if not (0.8 < fx < 1.6): raise RuntimeError(f"cambio anomalo {fx}")
    except Exception as e:
        log.error("EURUSD non disponibile (%s): salto le azioni USA in questo ciclo", e); fx = None
    quotes, skipped = {}, []
    for tk, info in UNIVERSE.items():
        if info["ccy"] == "USD" and fx is None: skipped.append(tk); continue
        try:
            q = get_quote(tk, info, t)
            q["open"] = market_open(info["mkt"], t)
            age = (t - q["ptime"]).total_seconds() / 60
            q["fresh"] = age <= STALE_MIN
            quotes[tk] = q
        except Exception as e:
            skipped.append(tk); log.error("%s: dati non disponibili, ciclo saltato per questo titolo (%s)", tk, e)
            s["errors"] = (s["errors"] + [dict(time=iso(t), ticker=tk, err=str(e)[:200])])[-200:]
    def fxof(tk): return fx if UNIVERSE[tk]["ccy"] == "USD" else 1.0
    def tradable(tk): q = quotes.get(tk); return q is not None and q["open"] and q["fresh"]
    def fx_at(tb):
        sub = fxdf.Close[fxdf.index <= tb] if fxdf is not None else []
        return float(sub.iloc[-1]) if len(sub) else fx

    events = []
    # ---- 0) recupero delle barre 1h perse (buco più lungo dell'intervallo, es. tra due corse di Actions)
    gap = gap_seconds(s, t)
    if gap is not None and gap > INTERVAL:
        log.info("ultimo ciclo %.0f min fa (intervallo %d min): recupero delle barre 1h perse", gap / 60, INTERVAL // 60)
    try: events += catch_up(s, quotes, fx_at, tradable, t)
    except Exception:
        log.error("recupero barre fallito, ciclo annullato:\n%s", traceback.format_exc()); s["cycles"] -= 1; raise
    # ---- 1) ExitManager + RiskManager sulle posizioni aperte
    for p in list(s["positions"]):
        tk = p["ticker"]; q = quotes.get(tk)
        if q is None: continue
        bars = q["bars"]; lb = bars.index[-1].isoformat()
        if lb != p.get("last_bar"):                       # nuove barre chiuse dopo l'acquisto -> aggiorna trailing
            new = bars[bars.index > pd.Timestamp(p.get("last_bar") or p["entry_bar"])]
            for _, row in new.iterrows(): risk.update(p, float(row.Close), float(row.atr14))
            p["last_bar"] = lb
        p["last_price"] = q["price"]; p["last_price_time"] = iso(q["ptime"])
        if not tradable(tk): continue
        price, f = q["price"], fxof(tk)
        events += exits(s, acct, p, f, t, price, price, price, lambda tg, price=price: price)

    # ---- 2) Scanner: nuovi ingressi sulla barra 1h appena chiusa
    cands = []
    for tk, q in quotes.items():
        bars = q["bars"]; lb = bars.index[-1].isoformat()
        is_new = s["last_bar"].get(tk) != lb
        s["last_bar"][tk] = lb
        if not is_new or not tradable(tk): continue
        if any(p["ticker"] == tk for p in s["positions"]): continue
        row = bars.iloc[-1]
        if scanner.signal(tk, row, len(bars)):
            cands.append((float(row.Close / row.sma50 - 1), tk, row))
    cands.sort(key=lambda c: c[0], reverse=True)                # più forte sopra la media = priorità
    # ---- limite di perdita giornaliera: controllo dopo uscite e aggiornamento prezzi, prima dei nuovi ingressi
    blocked = daily_check(s, t, equity_marked(s, fx or s.get("fx_last")))
    if blocked and cands:
        for _, tk, row in cands:
            log.info("  ingresso %s NON eseguito: blocco giornaliero attivo per il %s", tk, s["daily"]["day"])
        cands = []
    for strength, tk, row in cands:
        if len(s["positions"]) >= MAX_POS: break
        outlay = min(MAX_OUTLAY, s["cash"])
        if outlay < MIN_OUTLAY: break
        q = quotes[tk]
        ev = open_position(s, acct, risk, tk, row, bars_index(q), q["price"], fxof(tk), t, q["ptime"], outlay)
        if ev: events.append(ev)

    # ---- 3) equity
    mtm = sum(eur_value(p, p["last_price"], fxof(p["ticker"]) if fx else p["fx_entry"]) for p in s["positions"])
    eq = s["cash"] + mtm
    daily_check(s, t, eq)          # ricontrollo dopo eventuali acquisti (commissioni)
    s["equity"].append(dict(time=iso(t), equity=round(eq, 4), cash=round(s["cash"], 4), open=len(s["positions"])))
    trim_equity(s, t)
    s["fx_last"] = fx or s.get("fx_last"); s["last_cycle"] = iso(t)
    st = {tk: ("aperto" if q["open"] else "chiuso") + ("" if q["fresh"] or not q["open"] else "/dato vecchio") for tk, q in quotes.items()}
    dd = s.get("daily") or {}
    log.info("ciclo %d | equity %.2f EUR | cassa %.2f | posizioni %d | saltati %s | mercati %s | giorno %s: inizio %.2f, perdita %.2f, blocco giornaliero %s",
             s["cycles"], eq, s["cash"], len(s["positions"]), skipped or "-", st, dd.get("day"), dd.get("start_equity", 0.0),
             dd.get("loss", 0.0), "ATTIVO" if daily_blocked_now(s, t) else "no")
    for e in events: log.info("  %s", e)
    if not events: log.info("  nessuna operazione")
    return events

def bars_index(q): return q["bars"].index[-1].isoformat()

# ---------------------------------------------------------------- main
def setup_log(console):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    h = [logging.FileHandler(LOG)] + ([logging.StreamHandler()] if console else [])
    logging.basicConfig(level=logging.INFO, handlers=h, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)

def write_last_run(s, events):
    """Una riga sull'ultimo ciclo: va in git al posto dei log."""
    eq = s["equity"][-1]["equity"] if s.get("equity") else s["cash"]
    try: t = datetime.fromisoformat(s.get("last_cycle") or "")
    except Exception: t = now_utc()
    blocked = "ATTIVO" if daily_blocked_now(s, t) else "no"
    line = (f"{s.get('last_cycle')} | ciclo {s.get('cycles')} | equity {eq:.2f} EUR | "
            f"cassa {s['cash']:.2f} | posizioni {len(s['positions'])} | "
            f"operazioni {len(events)} | blocco {blocked}\n")
    with open(LAST_RUN, "w") as f: f.write(line)

def run_once(lockf):
    """Un ciclo. Se l'ultimo ciclo è più vecchio di INTERVAL, catch_up rielabora le barre 1h perse."""
    s = load_state()
    try: events = cycle(s)
    except Exception:
        log.error("ciclo fallito, stato non modificato:\n%s", traceback.format_exc()); return False
    write_last_run(s, events)
    save_state(s)
    return True

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="un ciclo e poi esce; recupero barre se l'ultimo ciclo è più vecchio dell'intervallo")
    ap.add_argument("--loop", action="store_true", help="ripete il ciclo ogni INTERVAL secondi")
    a = ap.parse_args()
    setup_log(console=not a.loop)
    lockf = open(LOCKFILE, "w")
    try: fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError: print("un'altra istanza è già attiva"); sys.exit(1)
    if a.loop:
        with open(PIDFILE, "w") as f: f.write(str(os.getpid()))
        log.info("avvio loop pid %d, intervallo %d s", os.getpid(), INTERVAL)
        while True:
            t0 = time.time(); run_once(lockf)
            time.sleep(max(60, INTERVAL - (time.time() - t0)))
    else:   # --once, o nessun flag: un solo ciclo
        if not run_once(lockf): sys.exit(1)

if __name__ == "__main__":
    main()
