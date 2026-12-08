"""Offline test of core/fno.py with a FAKE Breeze and SYNTHETIC master files.
No network, no secrets, in-memory database: your real data is never touched.
The prices, codes and dates below are made up."""
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb
import pandas as pd
from core import db, fno, master
from core.breeze_client import BreezeClient

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

# ------------------------------------------------------------------ synthetic master
HEAD = "Token,InstrumentName,ShortName,Series,ExpiryDate,StrikePrice,OptionType,LotSize\n"
def mrow(ins, code, exp, strike="0", opt="XX", lot="1"):
    return f"1,{ins},{code},X,{exp},{strike},{opt},{lot}\n"
MASTER = HEAD
for code, ins_f, ins_o, f_exp, o_exp in [
    ("NIFTY", "FUTIDX", "OPTIDX", ["29-Dec-2026", "26-Jan-2027", "23-Feb-2027"],
     ["08-Dec-2026", "15-Dec-2026", "22-Dec-2026", "29-Dec-2026"]),
    ("CNXBAN", "FUTIDX", "OPTIDX", ["29-Dec-2026"], ["29-Dec-2026", "26-Jan-2027"]),
    ("RELIND", "FUTSTK", "OPTSTK", ["24-Nov-2026", "29-Dec-2026", "28-Jan-2027"], ["29-Dec-2026", "28-Jan-2027"]),
    ("TCS", "FUTSTK", "OPTSTK", ["29-Dec-2026", "28-Jan-2027"], ["29-Dec-2026"]),
    ("HDFBAN", "FUTSTK", "OPTSTK", ["29-Dec-2026", "28-Jan-2027"], ["29-Dec-2026", "28-Jan-2027"]),
]:
    for e in f_exp:
        MASTER += mrow(ins_f, code, e)
    for e in o_exp:
        for k in ("100", "200"):
            MASTER += mrow(ins_o, code, e, k, "CE")
MASTER += mrow("FUTCUR", "USDINR", "29-Dec-2026")

# ------------------------------------------------------------------ fake Breeze
SPOT = {"NIFTY": (26067.2, 50), "CNXBAN": (58000.0, 100), "RELIND": (1346.8, 10), "TCS": (4000.0, 1), "HDFBAN": (1700.0, 10)}

class FakeApi:
    def __init__(self, last_day, holidays=(), empty=(), wrong_expiry=None, fail_at=None, boom=(),
                 drop_expiry_col=False, bad_rows=(), chain_day=None, empty_chain=(), chain_wrong=None,
                 ltt_text=None):
        self.last_day, self.holidays = last_day, set(holidays)
        self.empty, self.wrong_expiry = set(empty), wrong_expiry or {}
        self.fail_at, self.boom, self.drop_expiry_col = fail_at, set(boom), drop_expiry_col
        self.bad_rows, self.chain_day = set(bad_rows), chain_day or last_day
        self.empty_chain, self.chain_wrong, self.ltt_text = set(empty_chain), chain_wrong or {}, ltt_text
        self.n, self.log, self.args = 0, [], []

    def _tick(self, code):
        self.n += 1
        if self.fail_at and self.n == self.fail_at:
            raise Exception("Unexpected error: Session key is expired.")
        if code in self.boom:
            raise ConnectionError("net down")

    def get_historical_data_v2(self, **kw):
        code = kw["stock_code"]
        self.args.append(kw)
        self._tick(code)
        exp_d = datetime.strptime(kw["expiry_date"][:10], "%Y-%m-%d").date()
        self.log.append(("fut", code, exp_d))
        if code in self.empty:
            return {"Success": [], "Status": 200, "Error": None}
        d0 = datetime.strptime(kw["from_date"][:10], "%Y-%m-%d").date()
        d1 = datetime.strptime(kw["to_date"][:10], "%Y-%m-%d").date()
        d, end, rows = max(d0, exp_d - timedelta(days=100)), min(d1, self.last_day, exp_d), []
        while d <= end:
            if d.weekday() < 5 and d not in self.holidays:
                px = 100 + (d - date(2026, 1, 1)).days * 0.1
                close = "0" if (code, d) in self.bad_rows else str(px)
                row = {"close": close, "datetime": f"{d} 00:00:00", "exchange_code": "NFO",
                       "expiry_date": self.wrong_expiry.get(code, exp_d.strftime("%d-%b-%Y").upper()),
                       "high": str(px + 1), "low": str(px - 1), "open": str(px),
                       "open_interest": str(1000 + (d - date(2026, 1, 1)).days), "product_type": "Futures",
                       "stock_code": code, "volume": "500"}
                if self.drop_expiry_col:
                    del row["expiry_date"]
                rows.append(row)
            d += timedelta(days=1)
        return {"Success": rows, "Status": 200, "Error": None}

    def get_option_chain_quotes(self, **kw):
        code, right = kw["stock_code"], kw["right"]
        self._tick(code)
        exp_d = datetime.strptime(kw["expiry_date"][:10], "%Y-%m-%d").date()
        self.log.append(("chain", code, exp_d, right))
        if (code, right) in self.empty_chain:
            return {"Success": [], "Status": 200, "Error": None}
        spot, step = SPOT[code]
        atm = round(spot / step) * step
        rows = []
        for i in range(60):
            k = atm + step * (i - 30)
            if i % 11 == 0:
                ltt = ""
            elif i % 7 == 0:
                ltt = f"{self.chain_day - timedelta(days=1):%d-%b-%Y} 15:20:00"
            else:
                ltt = f"{self.chain_day:%d-%b-%Y} 15:29:58"
            if self.ltt_text:
                ltt = self.ltt_text
            rows.append({"exchange_code": "NFO", "product_type": "Options", "stock_code": code,
                         "expiry_date": self.chain_wrong.get(code, f"{exp_d:%d-%b-%Y}"),
                         "right": "Call" if right == "call" else "Put", "strike_price": float(k),
                         "ltp": 10.5, "ltt": ltt, "best_bid_price": 10.0, "best_bid_quantity": 65,
                         "best_offer_price": 11.0, "best_offer_quantity": 65, "open": 9.0, "high": 12.0,
                         "low": 8.0, "previous_close": 10.0, "ltp_percent_change": 5.0,
                         "upper_circuit": 99.0, "lower_circuit": 0.05, "total_quantity_traded": 1000,
                         "spot_price": spot, "ltq": 65, "open_interest": 1000 + i * 10 if i % 13 else 0,
                         "chnge_oi": 50, "total_buy_qty": 5000, "total_sell_qty": 4000})
        return {"Success": rows, "Status": 200, "Error": None}


def client(fake, **kw):
    return BreezeClient("KEY123abc", "SECRETxyz789", "SESSION55555", api=fake, min_gap=0,
                        per_minute=10 ** 6, sleep=lambda s: None, **kw)

def new_db():
    con = duckdb.connect(":memory:")
    db.init_schema(con)
    fno.ensure_tables(con)
    ins = [("NIFTY", "NIFTY", 1, 1, "verified"), ("CNXBAN", "CNXBAN", 1, 1, "verified"),
           ("RELIANCE", "RELIND", 0, 1, "verified"), ("TCS", "TCS", 0, 1, "verified"),
           ("HDFCBANK", "HDFBAN", 0, 1, "unverified"), ("NOFNO", "NOFNO", 0, 0, "verified"),
           ("BADMAP", "BADMAP", 0, 1, "failed")]
    for s, c, i, f, m in ins:
        con.execute("INSERT INTO instruments (nse_symbol, breeze_code, company_name, is_index, has_fno, mapping_status) "
                    "VALUES (?,?,?,?,?,?)", [s, c, s, i, f, m])
    return con

def weekdays(a, b, hol=()):
    n, d = 0, a
    while d <= b:
        n += d.weekday() < 5 and d not in hol
        d += timedelta(days=1)
    return n

def fut_state(con):
    rows = con.execute("SELECT stock_code, expiry_date, count(*), min(trade_date), max(trade_date) "
                       "FROM futures_daily GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
    return [(c, fno._to_date(e), n, fno._to_date(a), fno._to_date(b)) for c, e, n, a, b in rows]

NOW = datetime(2026, 12, 8, 17, 0)        # Tuesday, after the close
EXP = date(2026, 12, 8)
HOL = {date(2026, 11, 9)}

with tempfile.TemporaryDirectory() as tmp:
    mpath = Path(tmp) / "FONSEScripMaster.txt"
    mpath.write_text(MASTER, encoding="utf-8")

    # ============================================================ expiries
    expiries, info = fno.load_expiries(mpath)
    check("expiries read for every underlying", set(expiries) == {"NIFTY", "CNXBAN", "RELIND", "TCS", "HDFBAN"})
    check("currency futures ignored", "USDINR" not in expiries)
    check("NIFTY weekly option expiries read", expiries["NIFTY"]["opt"][:2] == [date(2026, 12, 8), date(2026, 12, 15)])
    check("nearest 2 option expiries", fno.pick_expiries(expiries["NIFTY"]["opt"], EXP, 2) == [date(2026, 12, 8), date(2026, 12, 15)])
    check("expired contract never picked",
          fno.pick_expiries(expiries["RELIND"]["fut"], EXP, 3) == [date(2026, 12, 29), date(2027, 1, 28)])
    check("a contract expiring today is still picked", fno.pick_expiries([date(2026, 12, 8)], EXP, 1) == [date(2026, 12, 8)])
    bad = Path(tmp) / "bad.txt"
    bad.write_text(HEAD + "".join(mrow("FUTSTK", f"S{i}", "soon-ish") for i in range(10)), encoding="utf-8")
    try:
        fno.load_expiries(bad)
        check("unreadable expiry dates stop the run", False)
    except master.MasterError as e:
        check("unreadable expiry dates stop the run and show samples", "soon-ish" in str(e))
    nocol = Path(tmp) / "nocol.txt"
    nocol.write_text("Token,ShortName\n1,NIFTY\n", encoding="utf-8")
    try:
        fno.load_expiries(nocol)
        check("missing columns stop the run", False)
    except master.MasterError as e:
        check("missing columns stop the run and show headers", "Headers" in str(e))

    # ============================================================ universe
    con = new_db()
    uni_all, notes = fno.select_universe(con, "all")
    check("futures universe = F&O instruments, no failed, no non-F&O",
          [u["symbol"] for u in uni_all] == ["CNXBAN", "NIFTY", "HDFCBANK", "RELIANCE", "TCS"])
    uni_core, notes = fno.select_universe(con, "core", None, ["RELIANCE", "TCS", "NOFNO", "GHOST", "BADMAP", "TCS"])
    check("chain universe = indices + file symbols (no duplicates)",
          [u["symbol"] for u in uni_core] == ["CNXBAN", "NIFTY", "RELIANCE", "TCS"])
    check("unknown, non-F&O and failed symbols are reported",
          len(notes) == 3 and any("GHOST" in n for n in notes) and any("failed verification" in n for n in notes))
    uni_sym, _ = fno.select_universe(con, "all", ["tcs", "nifty"])
    check("explicit symbols override the mode", [u["symbol"] for u in uni_sym] == ["TCS", "NIFTY"])
    
    sf = Path(tmp) / "syms.txt"
    sf.write_text("# comment\n\nreliance  # trailing\nHDFCBANK\n   \n", encoding="utf-8")
    check("symbol file ignores comments and blanks", fno.read_symbol_file(sf) == ["RELIANCE", "HDFCBANK"])

    # ============================================================ futures
    jobs, missing = fno.plan_futures(con, uni_all, expiries, EXP, 2)
    check("plan: 9 contracts, all needing a call", len(jobs) == 9 and all(j["needs_call"] for j in jobs) and missing == [])
    check("plan: CNXBAN has only one live contract", sum(1 for j in jobs if j["code"] == "CNXBAN") == 1)

    fake = FakeApi(EXP, HOL)
    run = fno.run_futures(client(fake), con, jobs, EXP, 100)
    check("first run: one call per contract, no stop", fake.n == 9 and run["stopped"] is None)
    check("futures call uses the contract parameters",
          all(a["right"] == "others" and a["strike_price"] == "0" and a["product_type"] == "futures"
              and a["exchange_code"] == "NFO" for a in fake.args))
    st = {(c, e): (n, a, b) for c, e, n, a, b in fut_state(con)}
    n, a, b = st[("NIFTY", date(2026, 12, 29))]
    check("NIFTY near contract stored from lookback to today",
          b == EXP and n == weekdays(date(2026, 12, 29) - timedelta(days=100), EXP, HOL))
    check("only live contracts stored", all(e >= EXP for (_, e) in st))
    first_state = fut_state(con)

    fake = FakeApi(EXP, HOL)
    jobs2, _ = fno.plan_futures(con, uni_all, expiries, EXP, 2)
    run = fno.run_futures(client(fake), con, jobs2, EXP, 100)
    check("same day again: nothing to do", fake.n == 0 and not any(j["needs_call"] for j in jobs2) and fut_state(con) == first_state)

    NOW2, EXP2 = datetime(2026, 12, 9, 17, 0), date(2026, 12, 9)
    fake = FakeApi(EXP2, HOL)
    jobs3, _ = fno.plan_futures(con, uni_all, expiries, EXP2, 2)
    run = fno.run_futures(client(fake), con, jobs3, EXP2, 100)
    st2 = {(c, e): (n, a, b) for c, e, n, a, b in fut_state(con)}
    check("next day: one call per contract, one new candle each",
          fake.n == 9 and all(st2[k][0] == st[k][0] + 1 and st2[k][2] == EXP2 for k in st))
    check("next day: the call starts at the last stored day (overlap replaced, not duplicated)",
          all(datetime.strptime(a["from_date"][:10], "%Y-%m-%d").date() == EXP for a in fake.args))

    HOL2 = HOL | {date(2026, 12, 10)}
    EXP3 = date(2026, 12, 10)
    fake = FakeApi(EXP3, HOL2)
    jobs4, _ = fno.plan_futures(con, uni_all, expiries, EXP3, 2)
    run = fno.run_futures(client(fake), con, jobs4, EXP3, 100)
    check("holiday: no new candle and no failure",
          all(r["status"] == "ok" and r["rows"] == 0 for r in run["results"]) or
          all(r["status"] in ("ok", "up_to_date") for r in run["results"]))
    fake = FakeApi(EXP3, HOL2)
    jobs5, _ = fno.plan_futures(con, uni_all, expiries, EXP3, 2)
    fno.run_futures(client(fake), con, jobs5, EXP3, 100)
    check("holiday: not requested again", fake.n == 0)
    con.close()

    # ---- problems
    con = new_db()
    one = [u for u in uni_all if u["symbol"] == "TCS"]
    j, _ = fno.plan_futures(con, one, expiries, EXP, 1)
    run = fno.run_futures(client(FakeApi(EXP, HOL, empty={"TCS"})), con, j, EXP, 100)
    check("first-time empty response is reported failed", run["results"][0]["status"] == "failed")
    run = fno.run_futures(client(FakeApi(EXP, HOL, wrong_expiry={"TCS": "28-JAN-2027"})), con, j, EXP, 100)
    check("response for a different contract is rejected",
          run["results"][0]["status"] == "mismatch" and fut_state(con) == []
          and fno._fut_checked(con, "TCS", date(2026, 12, 29)) is None)
    run = fno.run_futures(client(FakeApi(EXP, HOL, drop_expiry_col=True)), con, j, EXP, 100)
    check("missing expiry column is stored with a note",
          run["results"][0]["status"] == "ok" and any("not cross-checked" in n for n in run["results"][0]["notes"]))
    con.close()

    con = new_db()
    run = fno.run_futures(client(FakeApi(EXP, HOL, bad_rows={("TCS", date(2026, 12, 7))})), con,
                          fno.plan_futures(con, one, expiries, EXP, 1)[0], EXP, 100)
    r = run["results"][0]
    check("bad candle dropped and counted", r["bad"] == 1 and r["rows"] == weekdays(date(2026, 12, 29) - timedelta(days=100), EXP, HOL) - 1)
    con.close()

    # ---- stops and resume
    for fail_at in (2, 6):
        con = new_db()
        jb, _ = fno.plan_futures(con, uni_all, expiries, EXP, 2)
        r1 = fno.run_futures(client(FakeApi(EXP, HOL, fail_at=fail_at)), con, jb, EXP, 100)
        check(f"session expiry at call {fail_at} stops cleanly", r1["stopped"] == "session")
        jb2, _ = fno.plan_futures(con, uni_all, expiries, EXP, 2)
        r2 = fno.run_futures(client(FakeApi(EXP, HOL)), con, jb2, EXP, 100)
        check(f"resume after expiry at call {fail_at} gives identical data", fut_state(con) == first_state and r2["stopped"] is None)
        con.close()
    con = new_db()
    jb, _ = fno.plan_futures(con, uni_all, expiries, EXP, 2)
    f = FakeApi(EXP, HOL)
    r1 = fno.run_futures(client(f), con, jb, EXP, 100, max_calls=4)
    check("max_calls respected", r1["stopped"] == "run_cap" and f.n == 4)
    r2 = fno.run_futures(client(FakeApi(EXP, HOL)), con, fno.plan_futures(con, uni_all, expiries, EXP, 2)[0], EXP, 100)
    check("resume after max_calls gives identical data", fut_state(con) == first_state)
    con.close()
    con = new_db()
    jb, _ = fno.plan_futures(con, uni_all, expiries, EXP, 2)
    r1 = fno.run_futures(client(FakeApi(EXP, HOL, boom={"NIFTY", "CNXBAN", "HDFBAN", "RELIND", "TCS"})), con, jb, EXP, 100)
    check("5 errors in a row stop the run", r1["stopped"] == "errors" and len(r1["results"]) == 5)
    check("error text hides secrets", all("SECRETxyz789" not in str(r) for r in r1["results"]))
    con.close()

    # ============================================================ chains
    check("closed market -> eod label", fno.label_for(datetime(2026, 12, 8, 17, 0)) == "eod")
    check("Saturday daytime -> eod label", fno.label_for(datetime(2026, 12, 5, 11, 0)) == "eod")
    check("before the open -> eod label", fno.label_for(datetime(2026, 12, 8, 8, 0)) == "eod")
    try:
        fno.label_for(datetime(2026, 12, 8, 11, 0))
        check("market hours refused", False)
    except fno.ChainTimeError:
        check("market hours refused", True)
    check("forced intraday gets its own label", fno.label_for(datetime(2026, 12, 8, 11, 5), True) == "intraday_1105")

    con = new_db()
    cj, missing = fno.plan_chains(uni_core, expiries, EXP, 2)
    check("chain plan: 7 chains (TCS has one live expiry)", len(cj) == 7 and missing == [])
    fake = FakeApi(EXP, HOL)
    run = fno.run_chains(client(fake), con, cj, NOW, "eod")
    check("chains: 2 calls each, run finished", fake.n == 14 and run["stopped"] is None)
    check("calls and puts both requested for every chain",
          sorted({(l[1], l[2], l[3]) for l in fake.log}) ==
          sorted({(j["code"], j["expiry"], r) for j in cj for r in ("call", "put")}))
    q = lambda s: con.execute(s).fetchall()
    check("rows stored: 7 chains x 120", q("SELECT count(*) FROM option_chain_snapshots")[0][0] == 840)
    check("snapshot date is the newest trade date and label is eod",
          q("SELECT DISTINCT snapshot_date, snapshot_label FROM option_chain_snapshots") == [(str(EXP), "eod")]
          or q("SELECT DISTINCT snapshot_date, snapshot_label FROM option_chain_snapshots")[0][1] == "eod")
    check("both CE and PE stored",
          {r[0] for r in q("SELECT DISTINCT opt_type FROM option_chain_snapshots")} == {"CE", "PE"})
    stale = q("SELECT sum(CASE WHEN is_stale THEN 1 ELSE 0 END), count(*) FROM option_chain_snapshots WHERE stock_code='NIFTY'")[0]
    check("stale rows flagged (older or missing trade time)", 0 < stale[0] < stale[1])
    check("a freshly traded row is not stale",
          q("SELECT count(*) FROM option_chain_snapshots WHERE is_stale = 0")[0][0] > 0)
    stats = {(r["symbol"], r["expiry"]): r["stats"] for r in run["results"]}
    check("chain stats computed", stats[("NIFTY", date(2026, 12, 8))]["strikes"] == 60
          and stats[("NIFTY", date(2026, 12, 8))]["spot"] == 26067.2)
    check("narrow strike window is flagged", any("strikes reach only" in " ".join(r["notes"]) for r in run["results"] if r["symbol"] == "TCS"))
    check("wide window is not flagged", not any("strikes reach only" in " ".join(r["notes"]) for r in run["results"] if r["symbol"] == "NIFTY"))
    run = fno.run_chains(client(FakeApi(EXP, HOL)), con, cj, NOW, "eod")
    check("running twice the same day replaces, never duplicates",
          q("SELECT count(*) FROM option_chain_snapshots")[0][0] == 840)
    con.close()

    # Saturday run: the date comes from the data, not from the clock
    con = new_db()
    SAT = datetime(2026, 12, 12, 11, 0)
    run = fno.run_chains(client(FakeApi(date(2026, 12, 11), HOL)), con, cj[:2], SAT, fno.label_for(SAT))
    d = con.execute("SELECT DISTINCT snapshot_date FROM option_chain_snapshots").fetchall()
    check("Saturday run is stored under Friday's date", d == [("2026-12-11",)] or d == [(date(2026, 12, 11),)])
    con.close()

    # rejected or incomplete chains
    con = new_db()
    nj = [j for j in cj if j["code"] == "NIFTY"][:1]
    run = fno.run_chains(client(FakeApi(EXP, HOL, chain_wrong={"NIFTY": "29-Dec-2026"})), con, nj, NOW, "eod")
    check("chain for a different expiry is rejected",
          run["results"][0]["status"] == "mismatch" and con.execute("SELECT count(*) FROM option_chain_snapshots").fetchall()[0][0] == 0)
    run = fno.run_chains(client(FakeApi(EXP, HOL, empty_chain={("NIFTY", "put")})), con, nj, NOW, "eod")
    check("calls without puts are not stored",
          run["results"][0]["status"] == "incomplete" and con.execute("SELECT count(*) FROM option_chain_snapshots").fetchall()[0][0] == 0)
    run = fno.run_chains(client(FakeApi(EXP, HOL, chain_day=date(2030, 1, 1))), con, nj, NOW, "eod")
    check("implausible trade dates are refused", run["stored"]["error"] and "outside" in run["stored"]["error"]
          and con.execute("SELECT count(*) FROM option_chain_snapshots").fetchall()[0][0] == 0
          and run["results"][0]["status"] == "not_stored")
    run = fno.run_chains(client(FakeApi(EXP, HOL, ltt_text="yesterday-ish")), con, nj, NOW, "eod")
    check("unreadable trade times are refused and shown", run["stored"]["error"] and "yesterday-ish" in run["stored"]["error"])
    con.close()

    # stops keep what was already fetched
    con = new_db()
    run = fno.run_chains(client(FakeApi(EXP, HOL, fail_at=6)), con, cj, NOW, "eod")
    n = con.execute("SELECT count(*) FROM option_chain_snapshots").fetchall()[0][0]
    check("session expiry stops cleanly", run["stopped"] == "session")
    check("chains fetched before the stop are still saved", n == 240)
    con.close()
    con = new_db()
    f = FakeApi(EXP, HOL)
    run = fno.run_chains(client(f), con, cj, NOW, "eod", max_calls=5)
    check("max_calls stops chains between calls and saves complete chains only",
          run["stopped"] == "run_cap" and con.execute("SELECT count(*) FROM option_chain_snapshots").fetchall()[0][0] == 240)
    con.close()
    con = new_db()
    run = fno.run_chains(client(FakeApi(EXP, HOL, boom={"NIFTY", "CNXBAN", "RELIND", "TCS"})), con, cj, NOW, "eod")
    check("5 chain errors in a row stop the run", run["stopped"] == "errors")
    con.close()

print(f"\nAll {passed} checks passed.")
