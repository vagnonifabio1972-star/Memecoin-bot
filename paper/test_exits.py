"""Test sintetico (prezzi finti SOLO per verificare la logica di uscita; mai usato nel sistema live)."""
import paper, pandas as pd, numpy as np, tempfile, os, logging
from datetime import datetime, timezone, timedelta
logging.basicConfig(level=logging.WARNING)
paper.UNIVERSE = {"SOL-EUR": paper.UNIVERSE["SOL-EUR"]}
paper.coinbase_spot = lambda pair: (_ for _ in ()).throw(RuntimeError("off"))
t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
path = list(np.linspace(100, 99, 60)) + [101] + [104, 108, 111, 115, 121, 125, 130, 126, 118, 112]
clock = {"i": 60}
def fb(tk):
    i = clock["i"]; c = np.array(path[: i + 1])
    idx = pd.date_range(t0, periods=len(c), freq="1h", tz="UTC")
    return pd.DataFrame(dict(Open=c, High=c * 1.002, Low=c * 0.998, Close=c), index=idx)
paper.fetch_bars = fb
s = None
for i in range(60, len(path)):
    clock["i"] = i
    paper.now_utc = lambda i=i: t0 + timedelta(hours=i, minutes=61)  # barra i chiusa
    if s is None: s = paper.new_state()
    for e in paper.cycle(s): print(i, path[i], e)
    if s["positions"]: print("   stop", round(s["positions"][0]["stop"], 3))
print(s["closed"][0]["pnl_eur"] if s["closed"] else s["positions"])
