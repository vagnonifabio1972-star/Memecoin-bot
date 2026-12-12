#!/usr/bin/env python3
"""Sezione "Meme coin (soldi finti)" per il riepilogo serale. Uso: python mc_report.py [--data AAAA-MM-GG]"""
import argparse, json, os
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo
BASE = os.path.dirname(os.path.abspath(__file__))
ROME = ZoneInfo("Europe/Rome")
LABELS = {
    "eta_pool": "pool troppo giovane", "eta_sconosciuta": "eta pool sconosciuta", "liquidita": "liquidita troppo bassa",
    "volume24h": "volume 24h troppo basso", "quote_vecchia": "quotazione vecchia", "prezzo_fermo": "nessuno scambio recente",
    "prezzo_zero": "prezzo non disponibile", "impatto": "impatto sul prezzo > 1%", "ticker_copiato": "ticker copiato",
    "mint_authority": "il creatore puo stampare token", "freeze_authority": "il creatore puo congelare i token",
    "holder_concentrati": "token in mano a pochi", "rugcheck_pericolo": "RugCheck segnala pericolo",
    "transfer_hook": "regole di trasferimento speciali", "rugcheck_non_verificabile": "sicurezza non verificabile",
    "segnale_duplicato": "segnale duplicato", "gia_in_portafoglio": "gia in portafoglio", "max_posizioni": "gia 4 posizioni",
    "limite_giornaliero": "limite perdita giornaliera", "cassa": "liquidita insufficiente", "journal": "journal non scrivibile",
    "cambio": "cambio non disponibile"}
def _n(v):
    """Contatore intero, oppure lunghezza se il giorno e ancora nel formato a liste."""
    if isinstance(v, (list, tuple, set, dict)): return len(v)
    try: return int(v or 0)
    except (TypeError, ValueError): return 0
def e(x): return f"{x:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")
def pct(x): return f"{x:+.2f}%".replace(".", ",")
def px(x): return f"{x:.6g}".replace(".", ",")
ap = argparse.ArgumentParser(); ap.add_argument("--data"); a = ap.parse_args()
day = a.data or datetime.now(ROME).date().isoformat()
path = os.environ.get("MC_STATE") or os.path.join(BASE, "state.json")
print("MEME COIN (soldi finti)")
if not os.path.exists(path):
    print("  Il desk meme coin non ha ancora salvato dati."); raise SystemExit
s = json.load(open(path)); fx = s.get("fx_last") or 1.0
mtm = sum(p["qty"] * p["last_price"] / fx for p in s["positions"]); eq = s["cash"] + mtm; cap = s.get("capital", 400.0)
print(f"  Patrimonio: {e(eq)} contro {e(cap)} iniziali ({pct((eq / cap - 1) * 100)}) | liquidita {e(s['cash'])} | in posizioni {e(mtm)}")
print(f"  Ultimo controllo: {(s.get('last_cycle') or '-')[:16].replace('T', ' ')} (ora italiana), cicli {s['cycles']}, commissioni stimate finora {e(s['fees'])}")
d = s.get("days", {}).get(day, {})
if d.get("realized_eur", 0) <= -20: print("  ATTENZIONE: raggiunto il limite di perdita giornaliera (20 €): niente nuovi acquisti fino a domani.")
print(f"  Posizioni aperte ({len(s['positions'])}/4):")
for p in s["positions"]:
    val = p["qty"] * p["last_price"] / fx; cost = p["cost_eur"] * p["qty"] / p["qty0"]
    print(f"    {p['symbol']} dal {p['entry_time'][5:16].replace('T', ' ')}: entrata {px(p['entry'])} $, ora {px(p['last_price'])} $, "
          f"valore {e(val)} ({pct((val / cost - 1) * 100 if cost else 0)}), stop {px(p['stop'])} $" + (", meta gia venduta" if p["half_done"] else ""))
if not s["positions"]: print("    nessuna")
fills = [f for f in s.get("fills", []) if f["ts"][:10] == day]
print(f"  Operazioni di oggi ({len(fills)}):")
for f in fills:
    if f["side"] == "BUY": print(f"    {f['ts'][11:16]} ACQUISTO {f['symbol']} {e(f['eur'])} @ {px(f['price_usd'])} $")
    else: print(f"    {f['ts'][11:16]} VENDITA {f['symbol']} {e(f['eur'])} @ {px(f['price_usd'])} $ — {f['reason']} (risultato {e(f['pnl_eur'])})")
if not fills: print("    nessuna")
print(f"  Risultato realizzato oggi: {e(d.get('realized_eur', 0.0))}")
closed = s.get("closed", []); wins = sum(1 for c in closed if c["pnl_eur"] > 0)
if closed: print(f"  Operazioni chiuse finora: {len(closed)} (vinte {wins}, perse {len(closed) - wins}), totale {e(sum(c['pnl_eur'] for c in closed))}")
vet = {k: _n(v) for k, v in (d.get("vetoed") or {}).items()}
vet = {k: n for k, n in vet.items() if n}
nv = sum(vet.values())
print(f"  Oggi: candidati esaminati {_n(d.get('candidates', 0))}, scartati dal controllo {nv}, "
      f"senza segnale di slancio {_n(d.get('no_signal', 0))}, segnali d'acquisto {d.get('signals', 0)}")
if vet:
    top = Counter(vet).most_common(3)
    print("  Motivi di scarto piu frequenti: " + "; ".join(f"{LABELS.get(k, k)} ({n})" for k, n in top))
print("  (Simulazione: nessun wallet e nessun ordine reale. Dati DexScreener, GeckoTerminal, RugCheck.)")
