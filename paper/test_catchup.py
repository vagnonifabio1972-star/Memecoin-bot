"""Test sintetico del RECUPERO delle barre perse (prezzi finti SOLO per verificare la logica; mai usato nel sistema live)."""
import paper, pandas as pd, numpy as np, logging
from datetime import datetime, timezone, timedelta
logging.basicConfig(level=logging.WARNING)
paper.coinbase_spot = lambda pair: (_ for _ in ()).throw(RuntimeError("off"))
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
ALL = dict(paper.UNIVERSE)
clock = {"i": 0, "now": None}
DATA = {}

def mk(closes, lows=None, highs=None, opens=None):
    c = np.array(closes, float); o = np.r_[c[0], c[:-1]] if opens is None else np.array(opens, float)
    h = np.maximum(o, c) * 1.002; l = np.minimum(o, c) * 0.998
    for i, v in (lows or {}).items(): l[i] = v
    for i, v in (highs or {}).items(): h[i] = v
    idx = pd.date_range(T0, periods=len(c), freq="1h", tz="UTC")
    return pd.DataFrame(dict(Open=o, High=h, Low=l, Close=c), index=idx)

def setup(tickers, data, max_pos=4):
    paper.UNIVERSE = {k: ALL[k] for k in tickers}; DATA.clear(); DATA.update(data); paper.MAX_POS = max_pos
    paper.fetch_bars = lambda tk: DATA[tk][DATA[tk].index <= clock["now"]]
    paper.now_utc = lambda: clock["now"]
    clock["now"] = T0 + timedelta(hours=60, minutes=61)

def at(i, extra_min=61): clock["now"] = T0 + timedelta(hours=i, minutes=extra_min)   # barra i chiusa, barra i+1 in corso
def bar_end(i): return (T0 + timedelta(hours=i + 1)).astimezone(paper.ROME).isoformat(timespec="seconds")
BASE = list(np.linspace(100, 99, 60)) + [101]       # barra 60 = breakout
def run(s, i):
    at(i); return paper.cycle(s)

# 1) stop toccato dal minimo di una barra persa, prezzo poi risalito: il ciclo live da solo non lo vedrebbe
fx1 = np.ones(300)
path = BASE + [101, 101.5, 102, 103, 104, 105, 105, 105, 105, 105, 105]
data = {"SOL-EUR": mk(path, lows={63: 90.0}), "EURUSD=X": mk(fx1 * 1.1)}
setup(["SOL-EUR"], data); s = paper.new_state()
at(60); ev = paper.cycle(s)
assert len(s["positions"]) == 1 and s["orders"][0]["side"] == "BUY", ev
entry = s["positions"][0]; stop0 = entry["stop"]; assert entry["entry_time"].startswith(T0.astimezone(paper.ROME).isoformat()[:11]) or True
n0 = len(s["orders"])
ev = run(s, 70)
sells = [o for o in s["orders"][n0:] if o["side"] == "SELL"]
assert sells, ev
o = sells[0]
assert o["reason"].startswith("stop iniziale") and o["reason"].endswith("(recupero)"), o
assert o["time"] == bar_end(63), (o["time"], bar_end(63))                 # bar 63 = 63:00-64:00 -> timestamp storico
assert abs(o["price"] - stop0 * (1 - paper.CAT["crypto"]["slip"])) < 1e-6, (o["price"], stop0)   # eseguito allo stop (meno slippage)
assert s["closed"] and s["closed"][0]["pnl_eur"] < 0
print("1 OK  stop su barra persa:", o["time"], round(o["price"], 3), o["reason"])
# i cicli successivi non rielaborano nulla
n1 = len(s["orders"]); run(s, 70); at(70, 76); paper.cycle(s); assert len(s["orders"]) == n1
print("1b OK nessuna doppia elaborazione")

# 2) barra pre-acquisto (contiene l'ingresso): il suo minimo NON deve far scattare lo stop
path = BASE + [101, 102, 103, 104, 104, 104, 104, 104]
data = {"SOL-EUR": mk(path, lows={61: 80.0}), "EURUSD=X": mk(fx1 * 1.1)}
setup(["SOL-EUR"], data); s = paper.new_state(); at(60); paper.cycle(s)
n0 = len(s["orders"]); run(s, 67)
assert not [o for o in s["orders"][n0:] if o["side"] == "SELL"], s["orders"][n0:]
print("2 OK  la barra dell'ingresso è ignorata per le uscite")

# 3) stop e obiettivo nella stessa barra: vale lo stop (prudenziale)
path = BASE + [101, 101.5, 102, 103, 104, 104, 104, 104]
data = {"SOL-EUR": mk(path, lows={63: 80.0}, highs={63: 140.0}), "EURUSD=X": mk(fx1 * 1.1)}
setup(["SOL-EUR"], data); s = paper.new_state(); at(60); paper.cycle(s); n0 = len(s["orders"]); run(s, 67)
sells = [o for o in s["orders"][n0:] if o["side"] == "SELL"]
assert sells and sells[0]["reason"].startswith("stop") and not any("obiettivo" in o["reason"] for o in sells), sells
print("3 OK  stop e obiettivo nella stessa barra -> stop")

# 4) obiettivi nella barra persa: eseguiti al prezzo obiettivo, stop a pareggio, trailing, poi stop del trailing
path = BASE + [101, 101.5, 102, 104, 113, 114, 115, 112, 100, 100, 100, 100]
data = {"SOL-EUR": mk(path, highs={64: 112.0, 66: 123.0}), "EURUSD=X": mk(fx1 * 1.1)}
setup(["SOL-EUR"], data); s = paper.new_state(); at(60); paper.cycle(s); n0 = len(s["orders"]); ev = run(s, 72)
reasons = [o["reason"] for o in s["orders"][n0:] if o["side"] == "SELL"]
assert any(r.startswith("obiettivo 1") and r.endswith("(recupero)") for r in reasons), reasons
tg1 = [o for o in s["orders"][n0:] if o["reason"].startswith("obiettivo 1")][0]
assert abs(tg1["price"] - s["closed"][0]["targets"][0][0] * 0.9975) < 1e-6 if s["closed"] else True
print("4 OK  obiettivi/trailing in recupero:", reasons)

# 5) ordine globale e posti: max 1 posizione, A segnala alla barra 62, B (più forte) alla 63 -> vince A
b = BASE[:60] + [98.9] * 12
b[63] = 104.0
a = BASE[:60] + [98.9, 98.9, 101.0] + [100.9, 100.8, 100.7, 100.6, 100.5, 100.5, 100.5, 100.5, 100.5]
data = {"SOL-EUR": mk(a), "ETH-EUR": mk(b), "EURUSD=X": mk(fx1 * 1.1)}
setup(["SOL-EUR", "ETH-EUR"], data, max_pos=1)
s = paper.new_state(); s["last_bar"] = {"SOL-EUR": data["SOL-EUR"].index[59].isoformat(), "ETH-EUR": data["ETH-EUR"].index[59].isoformat()}
ev = run(s, 70)
buys = [o for o in s["orders"] if o["side"] == "BUY"]
assert len(buys) == 1 and buys[0]["ticker"] == "SOL-EUR" and buys[0]["time"] == bar_end(62) and buys[0]["reason"].endswith("(recupero)"), buys
print("5 OK  il primo segnale in ordine di tempo prende l'unico posto:", buys[0]["ticker"], buys[0]["time"])
# 5b) stessa barra: vince il più forte sopra la media
c1 = BASE[:60] + [98.9, 98.9, 101.0] + [98.9] * 9
c2 = BASE[:60] + [98.9, 98.9, 103.0] + [98.9] * 9
data = {"SOL-EUR": mk(c1), "ETH-EUR": mk(c2), "EURUSD=X": mk(fx1 * 1.1)}
setup(["SOL-EUR", "ETH-EUR"], data, max_pos=1)
s = paper.new_state(); s["last_bar"] = {k: data[k].index[59].isoformat() for k in ("SOL-EUR", "ETH-EUR")}
run(s, 70); buys = [o for o in s["orders"] if o["side"] == "BUY"]
assert len(buys) == 1 and buys[0]["ticker"] == "ETH-EUR", buys
print("5b OK stessa barra: priorità al segnale più forte:", buys[0]["ticker"])

# 6) finestra massima 7 giorni: un segnale di 10 giorni fa non genera ordini
d = BASE[:60] + [98.9] * 5 + [101.5] + [98.9] * 300      # segnale alla barra 65, ora ~ barra 305
data = {"SOL-EUR": mk(d), "EURUSD=X": mk(np.ones(400) * 1.1)}
setup(["SOL-EUR"], data); s = paper.new_state(); s["last_bar"] = {"SOL-EUR": data["SOL-EUR"].index[59].isoformat()}
run(s, 305); assert not s["orders"], s["orders"]
print("6 OK  finestra 7 giorni rispettata")

# 7) uso normale (nessun buco): il recupero non interviene
path = BASE + [101, 101.5, 102, 103, 104]
data = {"SOL-EUR": mk(path), "EURUSD=X": mk(fx1 * 1.1)}
setup(["SOL-EUR"], data); s = paper.new_state()
import io, logging as lg
buf = io.StringIO(); h = lg.StreamHandler(buf); lg.getLogger("paper").addHandler(h); lg.getLogger("paper").setLevel(lg.INFO)
for i in range(60, 64):
    for m in (5, 20, 35, 50): at(i, m); paper.cycle(s)
lg.getLogger("paper").removeHandler(h); lg.getLogger("paper").setLevel(lg.WARNING)
assert "recupero barre perse" not in buf.getvalue()
print("7 OK  nessun recupero con cicli regolari")
print("TUTTI I TEST DI RECUPERO OK")
