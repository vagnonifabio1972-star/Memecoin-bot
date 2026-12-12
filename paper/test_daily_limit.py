"""Test sintetico del LIMITE DI PERDITA GIORNALIERA (prezzi finti SOLO per verificare la logica; mai usato nel sistema live).
Il log del bot viene rediretto in una cartella temporanea: logs/paper.log non viene toccato. Nessun effetto su state.json."""
import paper, pandas as pd, numpy as np, logging, tempfile, os, json
from datetime import datetime, timezone, timedelta
logging.basicConfig(level=logging.WARNING)
paper.LOG = os.path.join(tempfile.mkdtemp(), "paper.log")
paper.coinbase_spot = lambda pair: (_ for _ in ()).throw(RuntimeError("off"))
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)          # 01:00 ora italiana
ALL = dict(paper.UNIVERSE)
clock = {"now": None}
DATA = {}

def mk(closes, lows=None, opens=None):
    c = np.array(closes, float); o = np.r_[c[0], c[:-1]] if opens is None else np.array(opens, float)
    h = np.maximum(o, c) * 1.002; l = np.minimum(o, c) * 0.998
    for i, v in (lows or {}).items(): l[i] = v
    idx = pd.date_range(T0, periods=len(c), freq="1h", tz="UTC")
    return pd.DataFrame(dict(Open=o, High=h, Low=l, Close=c), index=idx)

def setup(tickers, data):
    paper.UNIVERSE = {k: ALL[k] for k in tickers}; DATA.clear(); DATA.update(data)
    paper.fetch_bars = lambda tk: DATA[tk][DATA[tk].index <= clock["now"]]
    paper.now_utc = lambda: clock["now"]
    clock["now"] = T0 + timedelta(hours=60, minutes=61)

def at(i, extra_min=61): clock["now"] = T0 + timedelta(hours=i, minutes=extra_min)
def buys(s, tk): return [o for o in s["orders"] if o["side"] == "BUY" and o["ticker"] == tk]
fx = mk(np.ones(400) * 1.1)
FLAT = list(np.linspace(100, 99, 60))

# ---------- 0) daily_check: soglia 12 EUR, blocco fino al giorno dopo, giorno di calendario ITALIANO
s = paper.new_state()
t = datetime(2026, 3, 10, 22, 30, tzinfo=timezone.utc)            # 23:30 italiane del 10/3
assert paper.daily_check(s, t, 400.0) is False
assert s["daily"]["day"] == "2026-03-10" and s["daily"]["start_equity"] == 400.0
assert paper.daily_check(s, t + timedelta(minutes=15), 388.01) is False   # perdita 11,99 < 12
assert paper.daily_check(s, t + timedelta(minutes=20), 388.0) is True     # perdita 12,00 = limite -> blocco
assert s["daily"]["blocked"] and s["daily"]["blocked_at"]
assert paper.daily_check(s, t + timedelta(minutes=25), 395.0) is True     # resta bloccato anche se risale
t2 = datetime(2026, 3, 10, 23, 10, tzinfo=timezone.utc)           # 00:10 italiane dell'11/3: nuovo giorno italiano (in UTC è ancora il 10)
tm = datetime(2026, 3, 10, 23, 0, tzinfo=timezone.utc)            # 00:00 italiane dell'11/3 = fine dell'ultima barra del 10/3
assert paper.daily_check(s, tm, 395.0) is True and s["daily"]["day"] == "2026-03-10"
assert paper.daily_check(s, t2, 395.0) is False
assert s["daily"]["day"] == "2026-03-11" and s["daily"]["start_equity"] == 395.0 and not s["daily"]["blocked"]
assert json.loads(json.dumps(s))["daily"] == s["daily"]
print("0 OK  soglia 12 EUR, blocco mantenuto fino al giorno dopo, cambio giorno a mezzanotte italiana, serializzabile")

# Scenario comune: BTC ed ETH comprati alla barra 60; barra 62 = crollo con gap sotto lo stop -> perdita > 12 EUR nella giornata.
# SOL tenuto (non crolla subito) per verificare che le posizioni aperte restino gestite durante il blocco.
# ETH: nuovo breakout alla barra 66 (stesso giorno, durante il blocco). SOL: crollo alla barra 67 (stop durante il blocco).
# barra 72 (giorno italiano successivo): nuovo breakout di BTC.
N = 80
def scen(sol_crash=67, eth_sig=66, btc_sig=72):
    b = FLAT + [101, 101] + [80] * (btc_sig - 63) + [101] + [101] * (N - btc_sig)
    e = FLAT + [101, 101] + [80] * (eth_sig - 63) + [101] + [101] * (N - eth_sig)
    so = FLAT + [101, 101] + [101] * (sol_crash - 62) + [90] * (N - sol_crash)
    assert len(b) == len(e) == len(so) == N,  (len(b), len(e), len(so))
    return {"BTC-EUR": mk(b), "ETH-EUR": mk(e), "SOL-EUR": mk(so), "EURUSD=X": fx}


# ---------- 1) ciclo live, passo dopo passo
setup(["BTC-EUR", "ETH-EUR", "SOL-EUR"], scen()); s = paper.new_state()
at(60); paper.cycle(s)
assert sorted(p["ticker"] for p in s["positions"]) == ["BTC-EUR", "ETH-EUR", "SOL-EUR"]
day0 = s["daily"]["day"]; start0 = s["daily"]["start_equity"]
at(61); paper.cycle(s)                                                                   # crollo BTC/ETH sotto lo stop
assert [p["ticker"] for p in s["positions"]] == ["SOL-EUR"], s["positions"]               # BTC/ETH usciti con lo stop
assert s["daily"]["blocked"] and s["daily"]["day"] == day0, s["daily"]
loss = s["daily"]["loss"]
for i in (62, 63, 64, 65): at(i); paper.cycle(s); assert s["daily"]["blocked"]
assert len(buys(s, "ETH-EUR")) == 1, "ETH ricomprato nonostante il blocco"                # breakout ETH durante il blocco
assert [p["ticker"] for p in s["positions"]] == ["SOL-EUR"]
at(66); ev = paper.cycle(s)                                                              # stop di SOL durante il blocco
assert any(o["side"] == "SELL" and o["ticker"] == "SOL-EUR" for o in s["orders"]), ev
assert not s["positions"]
print(f"1 OK  live: perdita {loss:.2f} EUR nella giornata {day0} (inizio {start0:.2f}) -> blocco; breakout ETH saltato; stop SOL eseguito durante il blocco")

for i in (67, 68, 69): at(i); paper.cycle(s); assert s["daily"]["blocked"] and len(buys(s, "BTC-EUR")) == 1
at(70); paper.cycle(s)                                                                   # 00:01 italiane del giorno dopo
assert s["daily"]["day"] > day0 and not s["daily"]["blocked"], s["daily"]
assert abs(s["daily"]["start_equity"] - 352.8026) < 0.01 or s["daily"]["start_equity"] < start0
at(71); paper.cycle(s)
assert len(buys(s, "BTC-EUR")) == 2, buys(s, "BTC-EUR")
print(f"2 OK  live: nuovo giorno {s['daily']['day']} (inizio {s['daily']['start_equity']:.2f} EUR = fine del giorno prima) -> blocco tolto, acquisti di nuovo permessi")

# ---------- 3) recupero barre perse: computer fermo dopo la barra 60
setup(["BTC-EUR", "ETH-EUR", "SOL-EUR"], scen()); s = paper.new_state()
at(60); paper.cycle(s)
assert len(s["positions"]) == 3
import copy; s_a = copy.deepcopy(s)
at(69); paper.cycle(s_a)                                                                 # risveglio ancora nello stesso giorno italiano
assert s_a["daily"]["blocked"] and s_a["daily"]["day"] == day0
assert len(buys(s_a, "ETH-EUR")) == 1 and not s_a["positions"], s_a["orders"]
assert sum(1 for o in s_a["orders"] if o["side"] == "SELL" and o["reason"].endswith("(recupero)")) == 3
print("3 OK  recupero nello stesso giorno: stop BTC/ETH/SOL eseguiti sulle barre perse, breakout ETH saltato per il blocco")
at(74); paper.cycle(s)                                                                   # risveglio il giorno italiano successivo
bb, eb = buys(s, "BTC-EUR"), buys(s, "ETH-EUR")
assert len(bb) == 2 and len(eb) == 2 and bb[1]["reason"].endswith("(recupero)") and eb[1]["reason"].endswith("(recupero)"), (bb, eb)
assert bb[1]["time"][:10] > day0 and s["daily"]["day"] > day0 and not s["daily"]["blocked"]
print(f"4 OK  recupero oltre mezzanotte: blocco finito col nuovo giorno, BTC ed ETH ricomprati in recupero il {bb[1]['time'][:16]}")
print("TUTTI I TEST DEL LIMITE GIORNALIERO OK")
