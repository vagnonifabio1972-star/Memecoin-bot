"""
Sistema di "bot" cooperanti per trading simulato (solo carta, nessun ordine reale).
Ruoli:
  Scanner      -> trova i segnali di ingresso
  RiskManager  -> stop loss iniziale + stop progressivo (mai abbassato) + dimensione posizione
  ExitManager  -> vendite a scaglioni (take profit)
  Accountant   -> commissioni, slippage, tasse 26%, P&L, equity
Gli stessi componenti possono girare in tempo reale passando loro le barre giornaliere nuove.
"""
from dataclasses import dataclass, field
import numpy as np, pandas as pd

FEE = 1.0          # € per ordine (Trade Republic)
TAX = 0.26         # aliquota italiana sulle plusvalenze

# ---------------------------------------------------------------- indicatori
def add_indicators(df):
    df = df.copy()
    df["hh20"] = df.Close.rolling(20).max()
    df["sma50"] = df.Close.rolling(50).mean()
    pc = df.Close.shift(1)
    tr = pd.concat([df.High - df.Low, (df.High - pc).abs(), (df.Low - pc).abs()], axis=1).max(axis=1)
    df["atr14"] = tr.ewm(alpha=1/14, adjust=False).mean()   # ATR di Wilder
    return df

# ---------------------------------------------------------------- Scanner
class Scanner:
    """mode: 'breakout' (chiusura = massimo 20 gg e sopra media 50 gg) | 'periodic' (ogni N barre) | 'random'"""
    def __init__(self, mode="breakout", every=20, p=0.05, seed=0):
        self.mode, self.every, self.p = mode, every, p
        self.rng = np.random.default_rng(seed); self.count = {}
    def signal(self, ticker, row, i):
        if np.isnan(row.sma50): return False
        if self.mode == "breakout":
            return row.Close >= row.hh20 and row.Close > row.sma50
        if self.mode == "periodic":
            self.count[ticker] = self.count.get(ticker, -1) + 1
            return self.count[ticker] % self.every == 0
        return self.rng.random() < self.p

# ---------------------------------------------------------------- Posizione
@dataclass
class Position:
    ticker: str; entry_date: object; entry: float; qty0: float; qty: float
    stop: float; highest: float; atr0: float
    targets: list = field(default_factory=list)   # [(prezzo, quota_della_qty0 | None=tutto il resto)]
    t_done: int = 0; fees: float = 0.0; cash_in: float = 0.0; cash_out: float = 0.0
    exit_reason: str = ""; days: int = 0; first_partial: bool = False

# ---------------------------------------------------------------- RiskManager
class RiskManager:
    """style 'pct': stop iniziale init% e trailing trail% sotto la chiusura più alta (regole originali)
       style 'atr': stop 2×ATR, breakeven dopo il 1° scaglione, poi trailing 2×ATR (regole riviste)"""
    def __init__(self, style="pct", init=0.02, trail=0.02, atr_mult=2.0, risk=0.015,
                 size=400.0, min_size=400.0):
        self.__dict__.update(locals()); del self.__dict__["self"]
    def initial_stop(self, entry, atr):
        return entry * (1 - self.init) if self.style == "pct" else entry - self.atr_mult * atr
    def size_eur(self, entry, stop, equity, cash):
        if self.style == "pct":
            amt = self.size
        else:
            dist = max(entry - stop, 1e-9) / entry
            amt = max(self.risk * equity / dist, self.min_size)
        amt = min(amt, cash - FEE)
        need = self.size if self.style == "pct" else self.min_size
        return amt if amt >= need - 1e-9 else 0.0
    def update(self, pos, row):
        pos.highest = max(pos.highest, row.Close)
        if self.style == "pct":
            pos.stop = max(pos.stop, pos.highest * (1 - self.trail))
        elif pos.first_partial:
            be = pos.entry + 2 * FEE / max(pos.qty, 1e-12)        # prezzo di pareggio con commissioni
            pos.stop = max(pos.stop, be, pos.highest - self.atr_mult * row.atr14)

# ---------------------------------------------------------------- ExitManager
class ExitManager:
    """levels: lista di (guadagno, quota della posizione iniziale); quota None = vendi tutto il resto.
       Se l'ultimo livello manca, l'ultima parte esce solo con lo stop."""
    def __init__(self, levels=((0.10, 0.5), (0.20, 0.25), (0.50, None))):
        self.levels = levels
    def make_targets(self, entry):
        return [(entry * (1 + g), q) for g, q in self.levels]

# ---------------------------------------------------------------- Accountant
class Accountant:
    def __init__(self, capital, slip):
        self.cash = capital; self.capital = capital; self.slip = slip
        self.fees = 0.0; self.taxes = 0.0; self.realized_year = {}; self.loss_carry = 0.0
        self.trades = []
    def buy(self, pos_amt, price):
        px = price * (1 + self.slip)
        self.cash -= pos_amt + FEE; self.fees += FEE
        return px, pos_amt / px
    def sell(self, pos, qty, price, date):
        px = price * (1 - self.slip); proceeds = qty * px
        self.cash += proceeds - FEE; self.fees += FEE
        pos.fees += FEE; pos.cash_out += proceeds; pos.qty -= qty
        cost = qty * pos.entry * (1 + 0)  # costo già con slippage nel prezzo di entrata
        gain = proceeds - qty * pos.entry - FEE
        self.realized_year[date.year] = self.realized_year.get(date.year, 0.0) + gain
        return px
    def charge_buy_fee_to_year(self, date):
        self.realized_year[date.year] = self.realized_year.get(date.year, 0.0) - FEE
    def year_end_tax(self, year):
        g = self.realized_year.get(year, 0.0)
        net = g - self.loss_carry
        if net > 0:
            t = TAX * net; self.cash -= t; self.taxes += t; self.loss_carry = 0.0
        else:
            self.loss_carry = -net
