#!/usr/bin/env python3
"""
Desk meme coin Solana — SOLO SOLDI FINTI (paper trading).
Nessun wallet, nessuna chiave, nessuno swap reale: solo dati pubblici e una simulazione.

Pipeline (un solo programma Python, non agenti AI):
  SPOTTER        -> raccoglie pool Solana candidati (DexScreener + GeckoTerminal)
  CHALLENGER (1) -> controlli rapidi: eta pool, liquidita, volume 24h, quotazione fresca, ticker copiato nel lotto
  RESEARCHER     -> segnale di momentum semplice e falsificabile, con piano scritto (entrata, stop, uscite)
  CHALLENGER (2) -> controlli costosi solo sui segnali: impatto prezzo, ticker copiato (ricerca), RugCheck, segnale duplicato
  RISK MANAGER   -> 400 EUR, max 25 EUR a operazione, max 4 posizioni, 1 per token, stop perdita giornaliera 20 EUR
  ORDER OPERATOR -> ri-quota subito prima del "fill", slippage stimato dalla liquidita, commissioni ~1% per lato, cambio EUR/USD live
  RECORDER       -> journal.jsonl solo per gli eventi utili (segnale e suoi veti, SIZED, CONFIRMED,
                    EXPIRED, EXIT, CLOSED). I veti di routine diventano contatori del giorno in state.json.
"""
import argparse, fcntl, json, logging, os, sys, time
from logging.handlers import RotatingFileHandler
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
STATE = os.environ.get("MC_STATE") or os.path.join(BASE, "state.json")
JOURNAL = os.environ.get("MC_JOURNAL") or os.path.join(BASE, "journal.jsonl")
PIDFILE = os.path.join(BASE, "desk.pid"); LOCKFILE = os.path.join(BASE, "desk.lock")
ROME = ZoneInfo("Europe/Rome")

# ---------------- impostazioni (limiti dell'operatore) ----------------
CAPITAL_EUR = 400.0
MAX_ORDER_EUR = 25.0          # spesa massima per operazione, commissione inclusa
MAX_OPEN = 4
DAILY_LOSS_LIMIT_EUR = 20.0   # giornata italiana; raggiunto -> niente nuovi ingressi fino a domani
MAX_NEW_PER_CYCLE = 2
FEE_RATE = 0.01               # ~1% per lato (commissione DEX + priority fee, stima)
MIN_POOL_AGE_H = 2.0
MIN_LIQ_USD = 50_000.0
MIN_VOL24_USD = 100_000.0
MAX_QUOTE_AGE_S = 180
MAX_PRICE_IMPACT = 0.01
MAX_TOP10_PCT = 30.0
MAX_REQUOTE_DRIFT = 0.03      # se tra segnale e fill il prezzo si muove piu del 3% -> EXPIRED
DUP_SIGNAL_MIN = 60           # stesso token segnalato/valutato da meno di 60 min -> duplicato
REENTRY_COOLDOWN_H = 6        # dopo un'uscita, niente rientro sullo stesso token per 6 ore
STOP_PCT = 0.15; T1_PCT = 0.30; T1_FRACTION = 0.5; TRAIL_PCT = 0.20; TIME_STOP_H = 24
BE_MULT = (1 + FEE_RATE) / (1 - FEE_RATE)   # pareggio: copre commissioni di entrata e uscita
CYCLE_S = 300; CATCHUP_GAP_S = 600
SKIP_MINTS = {"So11111111111111111111111111111111111111112",  # SOL
              "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
              "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYb"}  # USDT

log = logging.getLogger("desk")
def now_ts(): return time.time()
def iso(ts): return datetime.fromtimestamp(ts, ROME).isoformat(timespec="seconds")
def rome_day(ts): return datetime.fromtimestamp(ts, ROME).date().isoformat()

# ---------------- rete con limiti di frequenza ----------------
_MIN_GAP = {"api.dexscreener.com": 1.1, "api.geckoterminal.com": 2.5, "api.rugcheck.xyz": 1.5,
            "api.coinbase.com": 0.5, "api.frankfurter.dev": 0.5}
_last_call = {}
API_ERRORS = {}
def get_json(url, timeout=20):
    import requests
    host = url.split("/")[2]
    for attempt in range(3):
        gap = _MIN_GAP.get(host, 1.0) - (time.time() - _last_call.get(host, 0))
        if gap > 0: time.sleep(gap)
        _last_call[host] = time.time()
        try:
            r = requests.get(url, timeout=timeout, headers={"Accept": "application/json", "User-Agent": "paper-desk/1.0"})
        except Exception as e:
            API_ERRORS[host] = API_ERRORS.get(host, 0) + 1; log.warning("rete %s: %s", host, e); time.sleep(2); continue
        if r.status_code == 429:
            API_ERRORS[host] = API_ERRORS.get(host, 0) + 1; log.warning("429 da %s, attendo", host); time.sleep(10 * (attempt + 1)); continue
        if r.status_code >= 500:
            API_ERRORS[host] = API_ERRORS.get(host, 0) + 1; time.sleep(3); continue
        if r.status_code != 200:
            API_ERRORS[host] = API_ERRORS.get(host, 0) + 1; log.warning("HTTP %s da %s", r.status_code, url[:120]); return None
        try: return r.json()
        except Exception: return None
    return None

# ---------------- stato e journal ----------------
def new_state():
    return dict(version=1, capital=CAPITAL_EUR, cash=CAPITAL_EUR, fees=0.0, positions=[], closed=[], fills=[],
                days={}, seen={}, cycles=0, last_cycle=None, last_cycle_ts=None, fx_last=None, paused_reason=None)

def _compact_day(d):
    """Liste di mint (formato vecchio) -> contatori interi. Il giorno resta piccolo."""
    c = d.get("candidates", 0)
    d["candidates"] = len(c) if isinstance(c, list) else int(c or 0)
    v = d.get("vetoed") or {}
    if not isinstance(v, dict): v = {}
    d["vetoed"] = {k: (len(x) if isinstance(x, list) else int(x or 0)) for k, x in v.items()}
    d.setdefault("signals", 0); d.setdefault("entries", 0); d.setdefault("expired", 0)
    d.setdefault("realized_eur", 0.0); d.setdefault("exits", 0)
    d["no_signal"] = int(d.get("no_signal") or 0)
    return d

def load_state():
    if not os.path.exists(STATE): return new_state()
    with open(STATE) as f: s = json.load(f)
    s.setdefault("days", {}); s.setdefault("signals_at", {}); s.setdefault("positions", [])
    s.setdefault("closed", []); s.setdefault("fills", []); s.setdefault("seen", {})
    for d in s["days"].values():
        if isinstance(d, dict): _compact_day(d)
    # "seen" serviva solo a non ripetere nel journal i veti di routine: non va tenuto.
    s["seen"] = {}
    return s

def save_state(s):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f: json.dump(s, f, indent=1)
    os.replace(tmp, STATE)

# Nel journal restano solo gli eventi che contano. REVIEWED entra solo se e un segnale
# (signal=True). I veti di routine non passano da qui: li contano note_candidate / note_veto.
_JOURNAL_KEEP = {"SIZED", "CONFIRMED", "EXPIRED", "EXIT", "CLOSED", "VETOED"}

class Recorder:
    """Journal append-only degli eventi utili: una riga nuova, mai riscritta."""
    def __init__(self, path=JOURNAL): self.path = path; self.ok = True
    def write(self, state, **kw):
        if state == "REVIEWED":
            if not kw.get("signal"): return
        elif state not in _JOURNAL_KEEP:
            return
        rec = dict(ts=iso(now_ts()), state=state, **kw)
        try:
            with open(self.path, "a") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n"); f.flush(); os.fsync(f.fileno())
        except Exception as e:
            self.ok = False; log.error("journal non scrivibile: %s (blocco i nuovi ingressi)", e)

def day_stats(s, day):
    d = s["days"].setdefault(day, dict(candidates=0, vetoed={}, signals=0, entries=0, expired=0,
                                       realized_eur=0.0, exits=0, no_signal=0))
    return _compact_day(d)

def note_candidate(s, day, _mint):
    """Un esame di un candidato in questo ciclo (non un token unico)."""
    d = day_stats(s, day); d["candidates"] = int(d["candidates"]) + 1

def note_veto(s, day, _mint, code):
    """Uno scarto, contato per motivo. I veti di routine non vanno nel journal."""
    d = day_stats(s, day); d["vetoed"][code] = int(d["vetoed"].get(code) or 0) + 1

# ---------------- SPOTTER ----------------
def spot_mints():
    """Raccoglie mint di token Solana da 4 elenchi pubblici. Ritorna {mint: [fonti]}."""
    found = {}
    def add(m, src):
        if m and m not in SKIP_MINTS: found.setdefault(m, []).append(src)
    for path, src in (("token-boosts/latest/v1", "dex_boost"), ("token-profiles/latest/v1", "dex_profile")):
        d = get_json("https://api.dexscreener.com/" + path)
        for it in (d or []):
            if it.get("chainId") == "solana": add(it.get("tokenAddress"), src)
    for kind in ("trending_pools", "new_pools"):
        d = get_json(f"https://api.geckoterminal.com/api/v2/networks/solana/{kind}")
        for it in ((d or {}).get("data") or []):
            bid = (((it.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "")
            add(bid.split("_", 1)[1] if bid.startswith("solana_") else None, "gt_" + kind.split("_")[0])
    return found

def fetch_pairs_for_mints(mints):
    """DexScreener tokens/v1 (max 30 indirizzi per chiamata). Ritorna {mint: quote del pool piu liquido}."""
    best, t = {}, now_ts()
    mints = list(mints)
    for i in range(0, len(mints), 30):
        d = get_json("https://api.dexscreener.com/tokens/v1/solana/" + ",".join(mints[i:i + 30]))
        for p in (d or []):
            q = pair_to_quote(p, t)
            if q and q["mint"] in mints:
                if q["mint"] not in best or q["liq"] > best[q["mint"]]["liq"]: best[q["mint"]] = q
    return best

def pair_to_quote(p, fetched_ts):
    try:
        if p.get("chainId") != "solana": return None
        tx = p.get("txns") or {}; vol = p.get("volume") or {}; pc = p.get("priceChange") or {}
        return dict(mint=p["baseToken"]["address"], symbol=(p["baseToken"].get("symbol") or "?").strip(),
                    name=p["baseToken"].get("name"), pair=p["pairAddress"], dex=p.get("dexId"),
                    quote_sym=(p.get("quoteToken") or {}).get("symbol"),
                    price=float(p.get("priceUsd") or 0), liq=float((p.get("liquidity") or {}).get("usd") or 0),
                    vol24=float(vol.get("h24") or 0), vol1h=float(vol.get("h1") or 0), vol5m=float(vol.get("m5") or 0),
                    pc5m=float(pc.get("m5") or 0), pc1h=float(pc.get("h1") or 0), pc24h=float(pc.get("h24") or 0),
                    b5=int((tx.get("m5") or {}).get("buys") or 0), s5=int((tx.get("m5") or {}).get("sells") or 0),
                    b1h=int((tx.get("h1") or {}).get("buys") or 0), s1h=int((tx.get("h1") or {}).get("sells") or 0),
                    created_ms=p.get("pairCreatedAt"), fetched=fetched_ts, url=p.get("url"))
    except Exception:
        return None

def requote_pair(pair):
    d = get_json("https://api.dexscreener.com/latest/dex/pairs/solana/" + pair)
    ps = (d or {}).get("pairs") or []
    return pair_to_quote(ps[0], now_ts()) if ps else None

# ---------------- CHALLENGER: controlli ----------------
LABELS = {
    "eta_pool": "pool troppo giovane (< 2 ore)", "eta_sconosciuta": "eta del pool sconosciuta",
    "liquidita": "liquidita sotto 50.000 $", "volume24h": "volume 24h sotto 100.000 $",
    "quote_vecchia": "quotazione vecchia", "prezzo_fermo": "nessuno scambio negli ultimi 5 minuti",
    "prezzo_zero": "prezzo non disponibile", "impatto": "impatto sul prezzo > 1%",
    "ticker_copiato": "ticker copiato (stesso simbolo con piu liquidita)", "mint_authority": "il creatore puo ancora stampare token",
    "freeze_authority": "il creatore puo congelare i token", "holder_concentrati": "primi 10 holder oltre il 30%",
    "rugcheck_pericolo": "RugCheck segnala un pericolo", "transfer_hook": "token con regole di trasferimento speciali",
    "rugcheck_non_verificabile": "sicurezza non verificabile (RugCheck)", "segnale_duplicato": "segnale duplicato o rientro troppo presto",
    "gia_in_portafoglio": "gia in portafoglio", "max_posizioni": "gia 4 posizioni aperte",
    "limite_giornaliero": "limite di perdita giornaliera raggiunto", "cassa": "liquidita insufficiente",
    "journal": "journal non scrivibile", "cambio": "cambio EUR/USD non disponibile",
}

def price_impact(trade_usd, liq_usd):
    """Stima pool a prodotto costante 50/50: lato quote = liq/2; impatto = x / (R + x)."""
    if liq_usd <= 0: return 1.0
    r = liq_usd / 2.0
    return trade_usd / (r + trade_usd)

def cheap_vetoes(q, t, batch_best_by_symbol=None):
    """Controlli che non costano chiamate. Ritorna lista di codici (vuota = passa)."""
    v = []
    if not q["price"] or q["price"] <= 0: v.append("prezzo_zero")
    if not q.get("created_ms"): v.append("eta_sconosciuta")
    elif (t - q["created_ms"] / 1000) / 3600 < MIN_POOL_AGE_H: v.append("eta_pool")
    if q["liq"] < MIN_LIQ_USD: v.append("liquidita")
    if q["vol24"] < MIN_VOL24_USD: v.append("volume24h")
    if t - q["fetched"] > MAX_QUOTE_AGE_S: v.append("quote_vecchia")
    if q["b5"] + q["s5"] == 0: v.append("prezzo_fermo")
    if batch_best_by_symbol is not None:
        other = batch_best_by_symbol.get(q["symbol"].upper())
        if other and other["mint"] != q["mint"] and other["liq"] > q["liq"]: v.append("ticker_copiato")
    return v

def copied_ticker_search(q):
    """Cerca su DexScreener altri mint Solana con lo stesso simbolo e piu liquidita. None = verifica fallita."""
    d = get_json("https://api.dexscreener.com/latest/dex/search?q=" + q["symbol"])
    if d is None: return None
    for p in (d.get("pairs") or []):
        if p.get("chainId") != "solana": continue
        b = p.get("baseToken") or {}
        if (b.get("symbol") or "").strip().upper() == q["symbol"].upper() and b.get("address") != q["mint"]:
            if float((p.get("liquidity") or {}).get("usd") or 0) > q["liq"]: return True
    return False

_rug_cache = {}
def rugcheck(mint):
    """Rapporto completo RugCheck (pubblico, senza login). Cache 30 minuti. None = non disponibile."""
    c = _rug_cache.get(mint)
    if c and time.time() - c[0] < 1800: return c[1]
    d = get_json(f"https://api.rugcheck.xyz/v1/tokens/{mint}/report", timeout=30)
    if d is not None and "mint" not in d and "token" not in d: d = None
    _rug_cache[mint] = (time.time(), d)
    return d

def rug_vetoes(rep):
    """Analizza il rapporto RugCheck. Esclude dai 'top holder' i conti dei pool (AMM) e dei locker."""
    if not rep: return ["rugcheck_non_verificabile"]
    v = []
    tok = rep.get("token") or {}
    mint_auth = rep.get("mintAuthority", tok.get("mintAuthority"))
    freeze_auth = rep.get("freezeAuthority", tok.get("freezeAuthority"))
    if mint_auth: v.append("mint_authority")
    if freeze_auth: v.append("freeze_authority")
    known = rep.get("knownAccounts") or {}
    excl = {a for a, k in known.items() if (k or {}).get("type") in ("AMM", "LOCKER")}
    for m in (rep.get("markets") or []):
        for key in ("pubkey", "liquidityA", "liquidityB"): 
            if m.get(key): excl.add(m[key])
        for key in ("liquidityAAccount", "liquidityBAccount"):
            if (m.get(key) or {}).get("owner"): excl.add(m[key]["owner"])
    holders = rep.get("topHolders")
    if holders is None: v.append("rugcheck_non_verificabile")
    else:
        real = [h for h in holders if h.get("owner") not in excl and h.get("address") not in excl]
        top10 = sum(float(h.get("pct") or 0) for h in sorted(real, key=lambda h: -float(h.get("pct") or 0))[:10])
        if top10 > MAX_TOP10_PCT: v.append("holder_concentrati")
    if rep.get("rugged") or any((r.get("level") == "danger") for r in (rep.get("risks") or [])): v.append("rugcheck_pericolo")
    th = (rep.get("token_extensions") or {}).get("transferHook")
    if th and (not isinstance(th, dict) or th.get("programId") or th.get("program_id")): v.append("transfer_hook")
    return v

def duplicate_signal(s, mint, t):
    last = (s.get("signals_at") or {}).get(mint)
    if last and t - last < DUP_SIGNAL_MIN * 60: return True
    for c in s["closed"]:
        if c["mint"] == mint and t - c["exit_ts"] < REENTRY_COOLDOWN_H * 3600: return True
    return False

# ---------------- RESEARCHER ----------------
def research(q):
    """Segnale di momentum falsificabile. Ritorna (True, piano) oppure (False, motivo)."""
    if not (q["pc1h"] > 0): return False, f"prezzo 1h non in salita ({q['pc1h']:+.1f}%)"
    if q["pc1h"] > 80: return False, f"gia salito troppo in 1h ({q['pc1h']:+.1f}%), rischio di comprare il picco"
    if not (q["pc5m"] > 0): return False, f"prezzo 5m non in salita ({q['pc5m']:+.1f}%)"
    pace = q["vol5m"] / max(q["vol1h"] / 12.0, 1e-9)
    if pace < 1.2: return False, f"volume 5m non in aumento (ritmo {pace:.2f}x della media oraria)"
    if not (q["b5"] > q["s5"] and q["b1h"] > q["s1h"]): return False, "acquisti non superiori alle vendite"
    if q["b5"] + q["s5"] < 5: return False, "troppi pochi scambi negli ultimi 5 minuti"
    p = q["price"]
    plan = dict(entry=p, stop=p * (1 - STOP_PCT), target1=p * (1 + T1_PCT), trail_pct=TRAIL_PCT, time_stop_h=TIME_STOP_H,
                thesis=(f"Momentum: {q['pc1h']:+.1f}% in 1h e {q['pc5m']:+.1f}% in 5m, volume 5m al ritmo {pace:.1f}x della media oraria, "
                        f"acquisti {q['b5']}>{q['s5']} (5m). Tesi sbagliata se il prezzo scende del 15% (stop) o non sale entro 24 ore."))
    return True, plan

def signal_score(q):
    return q["pc5m"] + q["pc1h"] / 4 + min(q["vol5m"] / max(q["vol1h"] / 12, 1e-9), 5)

# ---------------- RISK MANAGER ----------------
def realized_today(s, day): return s["days"].get(day, {}).get("realized_eur", 0.0)

def risk_check(s, mint, day, journal_ok=True, fx=None):
    """Ritorna (importo EUR da spendere, None) oppure (0, codice del rifiuto)."""
    if not journal_ok: return 0.0, "journal"
    if fx is None: return 0.0, "cambio"
    if any(p["mint"] == mint for p in s["positions"]): return 0.0, "gia_in_portafoglio"
    if len(s["positions"]) >= MAX_OPEN: return 0.0, "max_posizioni"
    if realized_today(s, day) <= -DAILY_LOSS_LIMIT_EUR: return 0.0, "limite_giornaliero"
    outlay = min(MAX_ORDER_EUR, s["cash"])
    if outlay < 5.0: return 0.0, "cassa"
    return round(outlay, 2), None

# ---------------- ORDER OPERATOR (simulato) ----------------
def fill_buy(outlay_eur, price_usd, liq_usd, fx):
    """fx = USD per 1 EUR. Commissione 1% sull'importo; slippage = impatto stimato dalla liquidita."""
    fee = outlay_eur * FEE_RATE
    net_eur = outlay_eur - fee
    usd = net_eur * fx
    imp = price_impact(usd, liq_usd)
    fill = price_usd * (1 + imp)
    return dict(qty=usd / fill, fill=fill, fee_eur=fee, cost_eur=outlay_eur, impact=imp)

def fill_sell(qty, price_usd, liq_usd, fx):
    usd_mid = qty * price_usd
    imp = price_impact(usd_mid, liq_usd)
    fill = price_usd * (1 - imp)
    gross_eur = qty * fill / fx
    fee = gross_eur * FEE_RATE
    return dict(fill=fill, gross_eur=gross_eur, fee_eur=fee, net_eur=gross_eur - fee, impact=imp)

def get_fx(s):
    d = get_json("https://api.coinbase.com/v2/exchange-rates?currency=EUR")
    try:
        fx = float(d["data"]["rates"]["USD"])
        if 0.8 < fx < 1.6: return fx, "coinbase"
    except Exception: pass
    d = get_json("https://api.frankfurter.dev/v1/latest?base=EUR&symbols=USD")
    try:
        fx = float(d["rates"]["USD"])
        if 0.8 < fx < 1.6: return fx, "bce"
    except Exception: pass
    return None, None

# ---------------- uscite ----------------
def sell(s, rec, p, qty, price, fx, reason, t, recovered=False):
    f = fill_sell(qty, price, p.get("liq") or MIN_LIQ_USD, fx)
    cost_part = p["cost_eur"] * qty / p["qty0"]
    pnl = f["net_eur"] - cost_part
    s["cash"] += f["net_eur"]; s["fees"] += f["fee_eur"]; p["qty"] -= qty; p["proceeds_eur"] += f["net_eur"]
    p["fees_eur"] += f["fee_eur"]
    day = rome_day(t); d = day_stats(s, day); d["realized_eur"] = round(d["realized_eur"] + pnl, 4); d["exits"] += 1
    lab = reason + (" (recupero)" if recovered else "")
    s["fills"].append(dict(ts=iso(t), side="SELL", symbol=p["symbol"], mint=p["mint"], qty=qty, price_usd=f["fill"],
                           eur=round(f["net_eur"], 4), fee_eur=round(f["fee_eur"], 4), pnl_eur=round(pnl, 4), reason=lab, pos_id=p["id"]))
    rec.write("EXIT", role="ORDER_OPERATOR", pos_id=p["id"], symbol=p["symbol"], mint=p["mint"], qty=qty, price_usd=f["fill"],
              eur=round(f["net_eur"], 4), pnl_eur=round(pnl, 4), reason=lab, recovered=recovered, fx=fx)
    return lab

def close_if_done(s, rec, p, t):
    if p["qty"] > p["qty0"] * 1e-9: return False
    pnl = p["proceeds_eur"] - p["cost_eur"]
    c = dict(p, exit_ts=t, exit_time=iso(t), pnl_eur=round(pnl, 4), pnl_pct=round(pnl / p["cost_eur"] * 100, 2), qty=0.0)
    s["closed"].append(c); s["positions"] = [x for x in s["positions"] if x["id"] != p["id"]]
    rec.write("CLOSED", role="RECORDER", pos_id=p["id"], symbol=p["symbol"], mint=p["mint"], pnl_eur=c["pnl_eur"], pnl_pct=c["pnl_pct"],
              esito="VINCENTE" if pnl > 0 else "PERDENTE", held_h=round((t - p["entry_ts"]) / 3600, 2))
    return True

def apply_exit_rules(s, rec, p, price, t, fx, recovered=False, low=None, high=None, open_=None, candle_ts=None):
    """Regole di uscita su un prezzo live (price) o su una candela (open_, high, low, price=close).
    Ordine: time stop, stop (vince sui pareggi), meta a +30% e stop a pareggio, trailing 20% dal massimo."""
    events = []
    lo = price if low is None else low; hi = price if high is None else high; op = price if open_ is None else open_
    tt = t if candle_ts is None else candle_ts
    if tt - p["entry_ts"] >= TIME_STOP_H * 3600:
        events.append(sell(s, rec, p, p["qty"], op if candle_ts else price, fx, "time stop 24 ore", t, recovered))
        close_if_done(s, rec, p, t); return events
    if lo <= p["stop"]:
        px = min(op, p["stop"]) if candle_ts else price
        why = "stop -15%" if not p["half_done"] else ("trailing stop" if p["stop"] > p["breakeven"] * 1.0001 else "stop a pareggio")
        events.append(sell(s, rec, p, p["qty"], px, fx, why, t, recovered))
        close_if_done(s, rec, p, t); return events
    if not p["half_done"] and hi >= p["target1"]:
        px = max(op, p["target1"]) if candle_ts else price
        events.append(sell(s, rec, p, p["qty0"] * T1_FRACTION, px, fx, "obiettivo +30%: venduta meta", t, recovered))
        p["half_done"] = True; p["stop"] = max(p["stop"], p["breakeven"]); p["peak"] = max(p["peak"], hi)
        return events   # trailing dalla candela/lettura successiva
    p["peak"] = max(p["peak"], hi)
    if p["half_done"]:
        p["stop"] = max(p["stop"], p["breakeven"], p["peak"] * (1 - TRAIL_PCT))
    return events

def fetch_candles(pair, since_ts, until_ts):
    """Candele da 1 minuto GeckoTerminal (prezzo in USD del token base) tra since e until, in ordine cronologico."""
    out, before = {}, int(until_ts)
    for _ in range(3):
        d = get_json(f"https://api.geckoterminal.com/api/v2/networks/solana/pools/{pair}/ohlcv/minute"
                     f"?aggregate=1&limit=1000&currency=usd&token=base&before_timestamp={before}")
        lst = ((((d or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list")) if d else None
        if lst is None: return None if not out else [out[k] for k in sorted(out)]
        for c in lst:
            if c[0] >= since_ts - 60: out[c[0]] = c
        if not lst or min(c[0] for c in lst) <= since_ts: break
        before = min(c[0] for c in lst)
    return [out[k] for k in sorted(out) if since_ts - 60 <= k < until_ts]

def catch_up(s, rec, t, fx):
    """Dopo un blocco della macchina: ripassa le candele minuto delle posizioni aperte. Mai nuovi ingressi qui."""
    evs = []
    for p in list(s["positions"]):
        since = p.get("last_check_ts") or p["entry_ts"]
        if t - since < CATCHUP_GAP_S: continue
        cs = fetch_candles(p["pair"], since, t)
        if cs is None:
            log.warning("recupero %s: candele non disponibili", p["symbol"]); continue
        for ts, o, h, l, c, *_ in cs:
            if ts + 60 <= since: continue
            evs += apply_exit_rules(s, rec, p, c, ts, fx, recovered=True, low=l, high=h, open_=o, candle_ts=ts)
            if not any(x["id"] == p["id"] for x in s["positions"]): break
            p["last_price"] = c
        p["last_check_ts"] = t
    return evs

# ---------------- ciclo ----------------
def cycle(s, rec, allow_entries=True):
    t = now_ts(); day = rome_day(t); API_ERRORS.clear()
    s.setdefault("signals_at", {})
    fx, fx_src = get_fx(s)
    if fx: s["fx_last"] = fx
    fx_use = fx or s.get("fx_last")
    out = dict(candidates=0, vetoed=0, signals=0, entries=0, exits=0, expired=0, catchup=0)
    # 1) recupero dopo il blocco
    gap = t - (s.get("last_cycle_ts") or t)
    in_catchup = False
    if s["positions"] and fx_use and gap >= CATCHUP_GAP_S:
        in_catchup = True
        ev = catch_up(s, rec, t, fx_use); out["catchup"] = len(ev); out["exits"] += len(ev)
        for e in ev: log.info("recupero: %s", e)
    elif gap >= CATCHUP_GAP_S: in_catchup = True
    # 2) SPOTTER
    found = spot_mints()
    mints = set(found) | {p["mint"] for p in s["positions"]}
    quotes = fetch_pairs_for_mints(mints)
    # 3) posizioni aperte: prezzo live, uscite con ri-quotazione
    for p in list(s["positions"]):
        q = quotes.get(p["mint"])
        if q and q["pair"] != p["pair"]:
            rq = requote_pair(p["pair"]); q = rq or q
        if not q or not fx_use:
            log.warning("%s: quotazione non disponibile, riprovo al prossimo ciclo", p["symbol"]); continue
        p["last_price"] = q["price"]; p["liq"] = q["liq"]; p["last_check_ts"] = t
        would = (t - p["entry_ts"] >= TIME_STOP_H * 3600) or q["price"] <= p["stop"] or (not p["half_done"] and q["price"] >= p["target1"])
        if would:  # ri-quotazione in uscita
            rq = requote_pair(p["pair"])
            if rq and rq["price"] > 0: q = rq; p["last_price"] = q["price"]; p["liq"] = q["liq"]
        ev = apply_exit_rules(s, rec, p, q["price"], t, fx_use)
        out["exits"] += len(ev)
        for e in ev: log.info("uscita %s: %s", p["symbol"], e)
    # 4) candidati: CHALLENGER rapido -> RESEARCHER -> CHALLENGER approfondito -> RISK -> OPERATOR
    cands = [q for m, q in quotes.items() if m in found and not any(p["mint"] == m for p in s["positions"])]
    out["candidates"] = len(cands)
    by_sym = {}
    for q in quotes.values():
        k = q["symbol"].upper()
        if k not in by_sym or q["liq"] > by_sym[k]["liq"]: by_sym[k] = q
    signals = []
    for q in cands:
        note_candidate(s, day, q["mint"])
        v = cheap_vetoes(q, now_ts(), by_sym)
        if v:
            # Veto rapido: solo il contatore del giorno, niente riga nel journal.
            out["vetoed"] += 1; note_veto(s, day, q["mint"], v[0]); continue
        ok, plan = research(q)
        if not ok:
            d = day_stats(s, day); d["no_signal"] = int(d.get("no_signal") or 0) + 1; continue
        signals.append((q, plan))
    signals.sort(key=lambda x: -signal_score(x[0]))
    new = 0
    for q, plan in signals:
        out["signals"] += 1; day_stats(s, day)["signals"] += 1
        rec.write("REVIEWED", role="RESEARCHER", mint=q["mint"], symbol=q["symbol"], pair=q["pair"], signal=True, plan=plan)
        if duplicate_signal(s, q["mint"], t):
            v = ["segnale_duplicato"]
        else:
            s["signals_at"][q["mint"]] = t
            v = []
            if in_catchup or not allow_entries:
                rec.write("EXPIRED", role="COORDINATOR", mint=q["mint"], symbol=q["symbol"], reason="ciclo di recupero: niente ingressi"); continue
            amt_eur = min(MAX_ORDER_EUR, s["cash"])
            if fx_use and price_impact(amt_eur * fx_use, q["liq"]) > MAX_PRICE_IMPACT: v.append("impatto")
            ct = copied_ticker_search(q)
            if ct is None or ct: v.append("ticker_copiato")
            v += rug_vetoes(rugcheck(q["mint"]))
        if v:
            out["vetoed"] += 1; note_veto(s, day, q["mint"], v[0])
            rec.write("VETOED", role="CHALLENGER", mint=q["mint"], symbol=q["symbol"], reasons=v, labels=[LABELS.get(x, x) for x in v]); continue
        if new >= MAX_NEW_PER_CYCLE:
            rec.write("EXPIRED", role="COORDINATOR", mint=q["mint"], symbol=q["symbol"], reason="massimo 2 nuovi ingressi per ciclo"); continue
        amt, why = risk_check(s, q["mint"], day, rec.ok, fx_use)
        if why:
            out["vetoed"] += 1; note_veto(s, day, q["mint"], why)
            rec.write("VETOED", role="RISK_MANAGER", mint=q["mint"], symbol=q["symbol"], reasons=[why], labels=[LABELS[why]]); continue
        rec.write("SIZED", role="RISK_MANAGER", mint=q["mint"], symbol=q["symbol"], eur=amt)
        # ORDER OPERATOR: ri-quota subito prima del fill
        rq = requote_pair(q["pair"])
        if not rq or rq["price"] <= 0:
            out["expired"] += 1; day_stats(s, day)["expired"] += 1
            rec.write("EXPIRED", role="ORDER_OPERATOR", mint=q["mint"], symbol=q["symbol"], reason="ri-quotazione fallita"); continue
        drift = rq["price"] / q["price"] - 1
        if abs(drift) > MAX_REQUOTE_DRIFT or now_ts() - rq["fetched"] > MAX_QUOTE_AGE_S or rq["liq"] < MIN_LIQ_USD:
            out["expired"] += 1; day_stats(s, day)["expired"] += 1
            rec.write("EXPIRED", role="ORDER_OPERATOR", mint=q["mint"], symbol=q["symbol"],
                      reason=f"prezzo mosso {drift*100:+.1f}% o liquidita scesa tra segnale e fill"); continue
        f = fill_buy(amt, rq["price"], rq["liq"], fx_use)
        if f["impact"] > MAX_PRICE_IMPACT:
            out["expired"] += 1; rec.write("EXPIRED", role="ORDER_OPERATOR", mint=q["mint"], symbol=q["symbol"], reason="impatto > 1% alla ri-quotazione"); continue
        pid = f"{q['symbol']}-{int(t)}"
        p = dict(id=pid, mint=q["mint"], symbol=q["symbol"], name=q.get("name"), pair=q["pair"], dex=q.get("dex"), url=q.get("url"),
                 entry_ts=t, entry_time=iso(t), entry=f["fill"], entry_mid=rq["price"], fx_entry=fx_use, qty0=f["qty"], qty=f["qty"],
                 cost_eur=amt, proceeds_eur=0.0, fees_eur=f["fee_eur"], stop=f["fill"] * (1 - STOP_PCT), target1=f["fill"] * (1 + T1_PCT),
                 breakeven=f["fill"] * BE_MULT, peak=f["fill"], half_done=False, last_price=rq["price"], liq=rq["liq"], last_check_ts=t,
                 thesis=plan["thesis"])
        s["cash"] -= amt; s["fees"] += f["fee_eur"]; s["positions"].append(p); new += 1
        out["entries"] += 1; day_stats(s, day)["entries"] += 1
        s["fills"].append(dict(ts=iso(t), side="BUY", symbol=q["symbol"], mint=q["mint"], qty=f["qty"], price_usd=f["fill"], eur=amt,
                               fee_eur=round(f["fee_eur"], 4), reason=plan["thesis"], pos_id=pid))
        rec.write("CONFIRMED", role="ORDER_OPERATOR", pos_id=pid, mint=q["mint"], symbol=q["symbol"], side="BUY", eur=amt, qty=f["qty"],
                  price_usd=f["fill"], impact_pct=round(f["impact"] * 100, 3), fx=fx_use, stop=p["stop"], target1=p["target1"], thesis=plan["thesis"])
        log.info("ACQUISTO simulato %s %.2f EUR @ %.10g $ (impatto %.2f%%)", q["symbol"], amt, f["fill"], f["impact"] * 100)
    # 5) pulizia e salvataggio
    for m in [m for m, v in s.get("signals_at", {}).items() if t - v > 86400]: del s["signals_at"][m]
    for d in sorted(s["days"])[:-14]: del s["days"][d]
    s["fills"] = s["fills"][-500:]
    s["cycles"] += 1; s["last_cycle_ts"] = t; s["last_cycle"] = iso(t); s["last_api_errors"] = dict(API_ERRORS)
    s["fx_src"] = fx_src
    mtm = sum(p["qty"] * p["last_price"] / (fx_use or p["fx_entry"]) for p in s["positions"])
    log.info("ciclo %d%s | candidati %d | veti %d | segnali %d | ingressi %d | uscite %d | scaduti %d | equity %.2f EUR | cassa %.2f | posizioni %d | errori API %s",
             s["cycles"], " (recupero)" if in_catchup else "", out["candidates"], out["vetoed"], out["signals"], out["entries"], out["exits"],
             out["expired"], s["cash"] + mtm, s["cash"], len(s["positions"]), API_ERRORS or "-")
    return out

def setup_logging():
    os.makedirs(os.path.join(BASE, "logs"), exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = RotatingFileHandler(os.path.join(BASE, "logs", "desk.log"), maxBytes=2_000_000, backupCount=3)
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    log.addHandler(fh); log.addHandler(sh); log.setLevel(logging.INFO)

def write_last_run(s, out):
    """Una riga sull'ultimo ciclo: va in git al posto dei log."""
    fx = s.get("fx_last") or 0.0
    mtm = 0.0
    for p in s["positions"]:
        fx_p = fx or p.get("fx_entry") or 1.0
        mtm += p["qty"] * p["last_price"] / fx_p
    line = (f"{s.get('last_cycle')} | ciclo {s.get('cycles')} | candidati {out['candidates']} | "
            f"veti {out['vetoed']} | segnali {out['signals']} | ingressi {out['entries']} | "
            f"uscite {out['exits']} | scaduti {out['expired']} | recupero {out['catchup']} | "
            f"equity {s['cash'] + mtm:.2f} EUR | cassa {s['cash']:.2f} | posizioni {len(s['positions'])}\n")
    with open(os.path.join(BASE, "last_run.txt"), "w") as f: f.write(line)

def run_once():
    s = load_state(); rec = Recorder()
    try:
        out = cycle(s, rec)
        write_last_run(s, out)
    finally:
        save_state(s)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--loop", action="store_true"); ap.add_argument("--once", action="store_true")
    a = ap.parse_args(); setup_logging()
    lock = open(LOCKFILE, "w")
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError: print("gia in esecuzione"); sys.exit(0)
    with open(PIDFILE, "w") as f: f.write(str(os.getpid()))
    if not a.loop:  # --once, o nessun flag: esattamente un ciclo, poi esce
        run_once(); return
    log.info("avvio loop (pid %d), ciclo ogni %d s — SOLO SOLDI FINTI", os.getpid(), CYCLE_S)
    while True:
        start = time.time()
        try: run_once()
        except Exception: log.exception("errore nel ciclo")
        time.sleep(max(10, CYCLE_S - (time.time() - start)))

if __name__ == "__main__":
    main()
