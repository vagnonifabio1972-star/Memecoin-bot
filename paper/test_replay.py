"""Test offline: riproduce gli ultimi ~40 giorni di barre 1h reali con il codice live (stato temporaneo, nessun effetto sullo stato vero)."""
import paper, pandas as pd, tempfile, os, logging
from datetime import timedelta
paper.STATE = os.path.join(tempfile.mkdtemp(), "state.json")
logging.basicConfig(level=logging.WARNING)
cache = {tk: paper.fetch_bars(tk) for tk in list(paper.UNIVERSE) + ["EURUSD=X"]}
paper.coinbase_spot = lambda pair: (_ for _ in ()).throw(RuntimeError("off"))
clock = {"t": None}
paper.now_utc = lambda: clock["t"]
paper.fetch_bars = lambda tk: cache[tk][cache[tk].index <= clock["t"] - timedelta(minutes=5)]
clock["t"] = cache["BTC-EUR"].index[-1].to_pydatetime(); s = paper.new_state()
start = cache["BTC-EUR"].index[-1] - timedelta(days=12)
for t in pd.date_range(start, cache["BTC-EUR"].index[-1] + timedelta(minutes=50), freq="15min"):
    clock["t"] = t.to_pydatetime()
    for e in paper.cycle(s): print(t.tz_convert("Europe/Rome").strftime("%d/%m %H:%M"), e)
print("equity finale", s["equity"][-1], "chiuse", len(s["closed"]), "aperte", len(s["positions"]), "commissioni", s["fees"])
for p in s["closed"]: print(p["ticker"], p["pnl_eur"], p["pnl_pct"])

paper.save_state(s); print("STATE", paper.STATE)
