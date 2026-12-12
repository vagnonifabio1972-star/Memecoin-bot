#!/usr/bin/env python3
"""Report in italiano del paper trading (soldi finti). Uso: python report.py [--data AAAA-MM-GG]"""
import json, os, sys, argparse
from datetime import datetime
from zoneinfo import ZoneInfo
BASE = os.path.dirname(os.path.abspath(__file__))
ROME = ZoneInfo("Europe/Rome"); TAX = 0.26
def e(x): return f"{x:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")
def n(x, d=4): return f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")
ap = argparse.ArgumentParser(); ap.add_argument("--data"); a = ap.parse_args()
day = a.data or datetime.now(ROME).date().isoformat()
s = json.load(open(os.environ.get("PAPER_STATE") or os.path.join(BASE, "state.json")))
fx = s.get("fx_last") or 1.0
def fxp(p): return fx if p["ccy"] == "USD" else 1.0
def val(p): return p["qty"] * p["last_price"] / fxp(p)
mtm = sum(val(p) for p in s["positions"]); eq = s["cash"] + mtm; cap = s["capital"]
print(f"PAPER TRADING (soldi finti) — report del {day}, ultimo ciclo {s['last_cycle']} (ora italiana)")
print(f"Patrimonio: {e(eq)} contro {e(cap)} iniziali ({n((eq/cap-1)*100, 2)}%) | liquidità {e(s['cash'])} | investito {e(mtm)}")
dl = s.get("daily") or {}
if dl.get("day") == day and dl.get("blocked"): print(f"Blocco giornaliero (limite perdita {n(dl.get('limit_eur', 12), 0)} €): ATTIVO oggi dalle {(dl.get('blocked_at') or '')[11:16]} — nessun nuovo acquisto fino a domani; posizioni aperte gestite normalmente")
elif dl.get("day") == day: print(f"Blocco giornaliero (limite perdita {n(dl.get('limit_eur', 12), 0)} €): non attivo oggi (inizio giornata {e(dl['start_equity'])}, variazione {e(dl['equity'] - dl['start_equity'])})")
else: print("Blocco giornaliero (limite perdita 12 €): non attivo" + ("" if dl else " (non ancora calcolato)"))
print(f"Commissioni pagate finora: {e(s['fees'])} ({len(s['orders'])} ordini) | cicli eseguiti: {s['cycles']}")
today = sorted((o for o in s["orders"] if o["time"][:10] == day), key=lambda o: o["time"])
print(f"\nOperazioni del giorno ({len(today)}):")
for o in today:
    verb = "ACQUISTO" if o["side"] == "BUY" else "VENDITA"
    print(f"  {o['time'][11:16]} {verb} {o['ticker']} ({o['cat']}) {e(o['eur'])} @ {n(o['price'])} {o['ccy']} — {o['reason']}")
if not today: print("  nessuna")
print(f"\nPosizioni aperte ({len(s['positions'])}/4):")
for p in s["positions"]:
    cost_open = p["cash_in"] * p["qty"] / p["qty0"]
    unreal = val(p) - cost_open
    nxt = p["targets"][p["t_done"]][0] if p["t_done"] < len(p["targets"]) else None
    print(f"  {p['ticker']} ({p['cat']}) dal {p['entry_time'][:16].replace('T',' ')}: entrata {n(p['entry'])}, ora {n(p['last_price'])} {p['ccy']}, "
          f"valore {e(val(p))}, non realizzato {e(unreal)} ({n(unreal/cost_open*100, 2)}%), stop {n(p['stop'])}"
          + (f", prossimo obiettivo {n(nxt)}" if nxt else ", ultimo 25% solo trailing")
          + (f", venduto {100 - p['qty']/p['qty0']*100:.0f}%" if p["t_done"] else ""))
if not s["positions"]: print("  nessuna")
print("\nTotali per categoria (realizzato = operazioni chiuse, al netto di commissioni):")
tot_real = 0.0
for cat in ("crypto", "azioni", "etf"):
    cl = [p for p in s["closed"] if p["cat"] == cat]; op = [p for p in s["positions"] if p["cat"] == cat]
    real = sum(p["pnl_eur"] for p in cl)
    part = sum(p["cash_out"] - p["cash_in"] * (1 - p["qty"] / p["qty0"]) - (p["fees"] - 1) for p in op)  # vendite parziali delle aperte
    unreal = sum(val(p) - p["cash_in"] * p["qty"] / p["qty0"] - 1 for p in op)
    fees = sum(p["fees"] for p in cl + op); wins = sum(1 for p in cl if p["pnl_eur"] > 0)
    tot_real += real + part
    print(f"  {cat:7s}: chiuse {len(cl)} (vinte {wins}), realizzato {e(real + part)}, aperte {len(op)} non realizzato {e(unreal)}, commissioni {e(fees)}")
print(f"\nRealizzato totale: {e(tot_real)} | tasse stimate 26%: {e(max(0, tot_real) * TAX)} | netto dopo tasse stimate: {e(tot_real - max(0, tot_real) * TAX)}")
print("(Simulazione: nessun ordine reale. Prezzi Yahoo Finance/Coinbase; ETF Xetra e azioni USA solo in orario di borsa.)")

# --- Meme coin (soldi finti): sezione separata, aggiunta il 12/12/2026. Non tocca i conti sopra. ---
try:
    import subprocess as _sp
    _mc_py = os.path.join(os.path.dirname(BASE), "mc_report.py")
    _mc = _sp.run([sys.executable, _mc_py, "--data", day], capture_output=True, text=True, timeout=60)
    print("\n" + (_mc.stdout.strip() or ("Meme coin (soldi finti): report non disponibile. " + _mc.stderr.strip()[-200:])))
except Exception as _e:
    print(f"\nMeme coin (soldi finti): report non disponibile ({_e})")
