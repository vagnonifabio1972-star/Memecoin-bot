import os, sys, json, tempfile, time, unittest
from unittest import mock
tmp = tempfile.mkdtemp()
os.environ["MC_STATE"] = os.path.join(tmp, "state.json"); os.environ["MC_JOURNAL"] = os.path.join(tmp, "journal.jsonl")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import desk as D

FX = 1.10
def q(**kw):
    t = time.time()
    base = dict(mint="M1", symbol="MEME", name="Meme", pair="P1", dex="raydium", quote_sym="SOL", price=1.0, liq=200_000, vol24=500_000,
                vol1h=60_000, vol5m=8_000, pc5m=2.0, pc1h=10.0, pc24h=20.0, b5=30, s5=10, b1h=300, s1h=200,
                created_ms=(t - 10 * 3600) * 1000, fetched=t, url="")
    base.update(kw); return base

class Rec:
    def __init__(self): self.rows = []; self.ok = True
    def write(self, state, **kw): self.rows.append(dict(state=state, **kw))

def pos(s, entry=1.0, qty=25.0, t0=None):
    t0 = t0 or time.time()
    p = dict(id="X-1", mint="M1", symbol="MEME", pair="P1", entry_ts=t0, entry_time=D.iso(t0), entry=entry, entry_mid=entry, fx_entry=FX,
             qty0=qty, qty=qty, cost_eur=25.0, proceeds_eur=0.0, fees_eur=0.25, stop=entry * 0.85, target1=entry * 1.3,
             breakeven=entry * D.BE_MULT, peak=entry, half_done=False, last_price=entry, liq=10_000_000, last_check_ts=t0)
    s["positions"].append(p); s["cash"] -= 25.0; return p

class TestRisk(unittest.TestCase):
    def test_size_and_limits(self):
        s = D.new_state(); day = D.rome_day(time.time())
        self.assertEqual(D.risk_check(s, "A", day, True, FX), (25.0, None))
        for i in range(4): s["positions"].append(dict(mint=f"Z{i}"))
        self.assertEqual(D.risk_check(s, "A", day, True, FX)[1], "max_posizioni")
        s["positions"] = [dict(mint="A")]
        self.assertEqual(D.risk_check(s, "A", day, True, FX)[1], "gia_in_portafoglio")
    def test_daily_loss_limit(self):
        s = D.new_state(); day = D.rome_day(time.time())
        D.day_stats(s, day)["realized_eur"] = -19.99
        self.assertIsNone(D.risk_check(s, "A", day, True, FX)[1])
        D.day_stats(s, day)["realized_eur"] = -20.0
        self.assertEqual(D.risk_check(s, "A", day, True, FX)[1], "limite_giornaliero")
        self.assertIsNone(D.risk_check(s, "A", "2099-01-01", True, FX)[1])   # giorno nuovo: si riparte
    def test_cash_journal_fx(self):
        s = D.new_state(); day = "2026-12-12"; s["cash"] = 3.0
        self.assertEqual(D.risk_check(s, "A", day, True, FX)[1], "cassa")
        s["cash"] = 12.0; self.assertEqual(D.risk_check(s, "A", day, True, FX), (12.0, None))
        self.assertEqual(D.risk_check(s, "A", day, False, FX)[1], "journal")
        self.assertEqual(D.risk_check(s, "A", day, True, None)[1], "cambio")
    def test_fill_math(self):
        f = D.fill_buy(25.0, 1.0, 200_000, FX)
        self.assertAlmostEqual(f["fee_eur"], 0.25); self.assertGreater(f["fill"], 1.0); self.assertLess(f["impact"], 0.001)
        self.assertAlmostEqual(f["qty"] * f["fill"], 24.75 * FX, places=6)
        g = D.fill_sell(f["qty"], 1.0, 200_000, FX)
        self.assertLess(g["net_eur"], 25.0); self.assertGreater(g["net_eur"], 24.4)   # andata e ritorno costa ~2%
    def test_price_impact(self):
        self.assertAlmostEqual(D.price_impact(250, 50_000), 250 / 25_250)
        self.assertGreater(D.price_impact(300, 50_000), 0.01 * 0.99 * 1.1)  # 300$ su 50k ~1.19%

class TestVeto(unittest.TestCase):
    def test_passes(self): self.assertEqual(D.cheap_vetoes(q(), time.time(), {}), [])
    def test_young_pool(self):
        self.assertIn("eta_pool", D.cheap_vetoes(q(created_ms=(time.time() - 3600) * 1000), time.time()))
        self.assertIn("eta_sconosciuta", D.cheap_vetoes(q(created_ms=None), time.time()))
    def test_thin_and_volume(self):
        v = D.cheap_vetoes(q(liq=49_999, vol24=99_000), time.time())
        self.assertIn("liquidita", v); self.assertIn("volume24h", v)
    def test_stale_quote(self):
        self.assertIn("quote_vecchia", D.cheap_vetoes(q(fetched=time.time() - 600), time.time()))
        self.assertIn("prezzo_fermo", D.cheap_vetoes(q(b5=0, s5=0), time.time()))
    def test_copied_ticker_in_batch(self):
        bigger = q(mint="ORIG", liq=900_000)
        self.assertIn("ticker_copiato", D.cheap_vetoes(q(), time.time(), {"MEME": bigger}))
        self.assertNotIn("ticker_copiato", D.cheap_vetoes(q(), time.time(), {"MEME": q()}))
    def test_copied_ticker_search(self):
        resp = {"pairs": [{"chainId": "solana", "baseToken": {"symbol": "meme", "address": "OTHER"}, "liquidity": {"usd": 1e6}}]}
        with mock.patch.object(D, "get_json", return_value=resp): self.assertTrue(D.copied_ticker_search(q()))
        with mock.patch.object(D, "get_json", return_value=None): self.assertIsNone(D.copied_ticker_search(q()))
    def test_rugcheck(self):
        self.assertEqual(D.rug_vetoes(None), ["rugcheck_non_verificabile"])
        good = dict(mint="M1", token={"mintAuthority": None, "freezeAuthority": None}, mintAuthority=None, freezeAuthority=None,
                    knownAccounts={"POOL": {"type": "AMM"}},
                    topHolders=[dict(owner="POOL", pct=80.0)] + [dict(owner=f"h{i}", pct=2.0) for i in range(12)], risks=[])
        self.assertEqual(D.rug_vetoes(good), [])          # il pool (AMM) non conta come holder: 10 x 2% = 20%
        bad = json.loads(json.dumps(good)); bad["mintAuthority"] = "XYZ"; bad["freezeAuthority"] = "XYZ"
        bad["topHolders"] = [dict(owner="whale", pct=25.0), dict(owner="w2", pct=6.0)]
        v = D.rug_vetoes(bad)
        for code in ("mint_authority", "freeze_authority", "holder_concentrati"): self.assertIn(code, v)
        danger = json.loads(json.dumps(good)); danger["risks"] = [{"level": "danger", "name": "rug history"}]
        self.assertIn("rugcheck_pericolo", D.rug_vetoes(danger))
        hook = json.loads(json.dumps(good)); hook["token_extensions"] = {"transferHook": None, "transferFeeConfig": None}
        self.assertEqual(D.rug_vetoes(hook), [])           # campo presente ma vuoto: nessun hook
        hook["token_extensions"] = {"transferHook": {"authority": "A", "programId": "PROG"}}
        self.assertIn("transfer_hook", D.rug_vetoes(hook))
        nohold = json.loads(json.dumps(good)); nohold["topHolders"] = None
        self.assertIn("rugcheck_non_verificabile", D.rug_vetoes(nohold))
    def test_duplicate_signal(self):
        s = D.new_state(); s["signals_at"] = {"M1": time.time() - 600}
        self.assertTrue(D.duplicate_signal(s, "M1", time.time())); self.assertFalse(D.duplicate_signal(s, "M2", time.time()))
        s["signals_at"] = {}; s["closed"] = [dict(mint="M1", exit_ts=time.time() - 3600)]
        self.assertTrue(D.duplicate_signal(s, "M1", time.time()))
    def test_research(self):
        ok, plan = D.research(q()); self.assertTrue(ok); self.assertAlmostEqual(plan["stop"], 0.85)
        self.assertFalse(D.research(q(pc5m=-1))[0]); self.assertFalse(D.research(q(pc1h=-1))[0])
        self.assertFalse(D.research(q(vol5m=4000))[0])      # ritmo 0,8x: volume non in aumento
        self.assertFalse(D.research(q(b5=5, s5=9))[0]); self.assertFalse(D.research(q(pc1h=120))[0])

class TestExits(unittest.TestCase):
    def setUp(self): self.s = D.new_state(); self.r = Rec()
    def test_stop_loss(self):
        p = pos(self.s); D.apply_exit_rules(self.s, self.r, p, 0.84, time.time(), FX)
        self.assertEqual(self.s["positions"], []); self.assertLess(self.s["closed"][0]["pnl_eur"], -3.5)
        self.assertEqual(self.r.rows[-1]["esito"], "PERDENTE")
    def test_half_then_breakeven_then_trailing(self):
        p = pos(self.s); t = time.time()
        D.apply_exit_rules(self.s, self.r, p, 1.31, t, FX)
        self.assertTrue(p["half_done"]); self.assertAlmostEqual(p["qty"], 12.5); self.assertAlmostEqual(p["stop"], D.BE_MULT)
        D.apply_exit_rules(self.s, self.r, p, 2.0, t, FX)        # nuovo massimo: trailing a 1,60
        self.assertAlmostEqual(p["stop"], 1.6)
        D.apply_exit_rules(self.s, self.r, p, 1.9, t, FX); self.assertEqual(len(self.s["positions"]), 1)
        D.apply_exit_rules(self.s, self.r, p, 1.55, t, FX)
        self.assertEqual(self.s["positions"], []); c = self.s["closed"][0]
        self.assertGreater(c["pnl_eur"], 0); self.assertIn("trailing", self.s["fills"][-1]["reason"])
    def test_breakeven_exit_after_half(self):
        p = pos(self.s); t = time.time()
        D.apply_exit_rules(self.s, self.r, p, 1.30, t, FX); D.apply_exit_rules(self.s, self.r, p, 1.0, t, FX)
        self.assertEqual(self.s["positions"], []); self.assertIn("pareggio", self.s["fills"][-1]["reason"])
        self.assertGreater(self.s["closed"][0]["pnl_eur"], 0)
    def test_time_stop(self):
        p = pos(self.s, t0=time.time() - 25 * 3600); D.apply_exit_rules(self.s, self.r, p, 1.05, time.time(), FX)
        self.assertEqual(self.s["positions"], []); self.assertIn("time stop", self.s["fills"][-1]["reason"])
    def test_candle_stop_wins_tie(self):
        p = pos(self.s); ts = time.time()
        D.apply_exit_rules(self.s, self.r, p, 1.0, ts, FX, recovered=True, low=0.80, high=1.40, open_=1.0, candle_ts=ts)
        self.assertEqual(self.s["positions"], []); f = self.s["fills"][-1]
        self.assertIn("stop -15%", f["reason"]); self.assertIn("(recupero)", f["reason"])
    def test_candle_gap_down_fills_at_open(self):
        p = pos(self.s); ts = time.time()
        D.apply_exit_rules(self.s, self.r, p, 0.6, ts, FX, recovered=True, low=0.5, high=0.7, open_=0.7, candle_ts=ts)
        self.assertLess(self.s["fills"][-1]["price_usd"], 0.7)
    def test_daily_realized_counts(self):
        p = pos(self.s); D.apply_exit_rules(self.s, self.r, p, 0.5, time.time(), FX)
        self.assertLess(D.realized_today(self.s, D.rome_day(time.time())), -12)

class TestCatchUp(unittest.TestCase):
    def test_replay_candles_and_no_entries(self):
        s = D.new_state(); r = Rec(); t0 = time.time() - 3 * 3600
        p = pos(s, t0=t0); p["last_check_ts"] = t0
        candles = [[int(t0 + 60 * i), 1.0, 1.05, 0.98, 1.02, 10] for i in range(5)] + \
                  [[int(t0 + 600), 1.02, 1.35, 1.0, 1.3, 10], [int(t0 + 660), 1.3, 1.6, 1.3, 1.55, 10], [int(t0 + 720), 1.5, 1.5, 1.2, 1.25, 10]]
        with mock.patch.object(D, "fetch_candles", return_value=candles):
            ev = D.catch_up(s, r, time.time(), FX)
        self.assertEqual(len(ev), 2); self.assertTrue(all("(recupero)" in e for e in ev))
        self.assertEqual(s["positions"], []); self.assertIn("trailing", s["fills"][-1]["reason"])
        self.assertAlmostEqual(s["fills"][-1]["price_usd"], 1.28, places=2)   # stop 0,8 x 1,60 (meno slippage minimo)
    def test_cycle_skips_entries_after_gap(self):
        s = D.new_state(); s["last_cycle_ts"] = time.time() - 3600; r = Rec()
        qq = q()
        with mock.patch.object(D, "get_fx", return_value=(FX, "test")), \
             mock.patch.object(D, "spot_mints", return_value={"M1": ["test"]}), \
             mock.patch.object(D, "fetch_pairs_for_mints", return_value={"M1": qq}), \
             mock.patch.object(D, "requote_pair", return_value=qq), \
             mock.patch.object(D, "copied_ticker_search", return_value=False), \
             mock.patch.object(D, "rugcheck", return_value=None):
            out = D.cycle(s, r)
            self.assertEqual(out["entries"], 0)
            self.assertTrue(any(x["state"] == "EXPIRED" and "recupero" in x["reason"] for x in r.rows))
    def test_cycle_enters_when_all_checks_pass(self):
        s = D.new_state(); s["last_cycle_ts"] = time.time() - 60; r = Rec(); qq = q()
        good = dict(mint="M1", mintAuthority=None, freezeAuthority=None, topHolders=[dict(owner="a", pct=5.0)], risks=[])
        with mock.patch.object(D, "get_fx", return_value=(FX, "test")), \
             mock.patch.object(D, "spot_mints", return_value={"M1": ["test"]}), \
             mock.patch.object(D, "fetch_pairs_for_mints", return_value={"M1": qq}), \
             mock.patch.object(D, "requote_pair", return_value=qq), \
             mock.patch.object(D, "copied_ticker_search", return_value=False), \
             mock.patch.object(D, "rugcheck", return_value=good):
            out = D.cycle(s, r)
        self.assertEqual(out["entries"], 1); self.assertAlmostEqual(s["cash"], 375.0)
        states = [x["state"] for x in r.rows]
        for st in ("REVIEWED", "SIZED", "CONFIRMED"): self.assertIn(st, states)
    def test_cycle_vetoes_unverifiable_rugcheck(self):
        s = D.new_state(); s["last_cycle_ts"] = time.time() - 60; r = Rec(); qq = q()
        with mock.patch.object(D, "get_fx", return_value=(FX, "test")), \
             mock.patch.object(D, "spot_mints", return_value={"M1": ["test"]}), \
             mock.patch.object(D, "fetch_pairs_for_mints", return_value={"M1": qq}), \
             mock.patch.object(D, "copied_ticker_search", return_value=False), \
             mock.patch.object(D, "rugcheck", return_value=None):
            out = D.cycle(s, r)
        self.assertEqual(out["entries"], 0); self.assertIn("rugcheck_non_verificabile", [x for x in r.rows if x["state"] == "VETOED"][0]["reasons"])

class TestJournal(unittest.TestCase):
    def test_routine_veto_is_counted_not_journaled(self):
        s = D.new_state(); s["last_cycle_ts"] = time.time() - 60; r = Rec()
        thin = q(liq=1_000)          # scarto rapido: liquidita
        flat = q(mint="M2", symbol="FLAT", pair="P2", pc5m=-1)  # passa i controlli, niente segnale
        with mock.patch.object(D, "get_fx", return_value=(FX, "test")), \
             mock.patch.object(D, "spot_mints", return_value={"M1": ["test"], "M2": ["test"]}), \
             mock.patch.object(D, "fetch_pairs_for_mints", return_value={"M1": thin, "M2": flat}):
            out = D.cycle(s, r)
        self.assertEqual(out["entries"], 0); self.assertEqual(out["signals"], 0)
        self.assertEqual(r.rows, [])
        day = D.rome_day(time.time()); d = s["days"][day]
        self.assertEqual(d["candidates"], 2)
        self.assertGreaterEqual(d["vetoed"].get("liquidita", 0), 1)
        self.assertGreaterEqual(d["no_signal"], 1)
        self.assertIsInstance(d["candidates"], int)
        self.assertIsInstance(d["vetoed"]["liquidita"], int)
    def test_recorder_keeps_signal_detail_only(self):
        rec = D.Recorder(D.JOURNAL)
        rec.write("REVIEWED", signal=False, reason="niente slancio")
        rec.write("OBSERVED", symbol="X")
        rec.write("REVIEWED", signal=True, symbol="MEME", plan={"entry": 1})
        rec.write("VETOED", role="CHALLENGER", reasons=["rugcheck_non_verificabile"])
        rec.write("SIZED", eur=25); rec.write("CONFIRMED", symbol="MEME")
        rec.write("EXPIRED", reason="ciclo di recupero: niente ingressi")
        rec.write("EXIT", reason="stop -15%"); rec.write("CLOSED", esito="PERDENTE")
        with open(D.JOURNAL) as f:
            states = [json.loads(x)["state"] for x in f if x.strip()]
        self.assertEqual(states, ["REVIEWED", "VETOED", "SIZED", "CONFIRMED", "EXPIRED", "EXIT", "CLOSED"])
    def test_old_day_lists_become_counters(self):
        raw = D.new_state()
        raw["days"]["2026-12-12"] = dict(candidates=["A", "B", "C"], vetoed={"eta_pool": ["A", "B"]},
                                          signals=1, entries=0, expired=0, realized_eur=-1.5, exits=0)
        raw["seen"] = {"A": {"k": "VETOED|eta_pool", "t": 1}}
        with open(D.STATE, "w") as f: json.dump(raw, f)
        s = D.load_state()
        self.assertEqual(s["days"]["2026-12-12"]["candidates"], 3)
        self.assertEqual(s["days"]["2026-12-12"]["vetoed"]["eta_pool"], 2)
        self.assertEqual(s["days"]["2026-12-12"]["realized_eur"], -1.5)
        self.assertEqual(s["seen"], {})

if __name__ == "__main__": unittest.main(verbosity=1)
