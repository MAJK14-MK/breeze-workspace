"""Offline test of core/master.py with SYNTHETIC master files shaped like the
real ones (including a BSE F&O file that must NOT be picked).
No network, no secrets; uses a temporary folder and an in-memory database.
The codes below are made-up examples, not Breeze's real data."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb
from core import db, master

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

# Header written like the real file: first name bare, the rest quoted after a space.
EQ_A = '''Token, "ShortName", "Series", "CompanyName", "ticksize", "Lotsize", "ExchangeCode"
0,RELIND,EQ,RELIANCE INDUSTRIES LTD,0.01,1,RELIANCE
0,HDFBAN,EQ,HDFC BANK LIMITED,0.01,1,HDFCBANK
0,HDFBAN,W1,HDFC BANK LIMITED 1461 HDFC BANK WARRANT AUG 23,0.01,1,HDFCBANK 1461 HDFCBANK
0,STABAN,EQ,STATE BANK OF INDIA,0.01,1,SBIN
0,ABCXYZ,BE,NO FNO COMPANY LTD,0.01,1,NOFNO
0,DUPONE,BE,DUP COMPANY BE,0.01,1,DUPCO
0,DUPTWO,EQ,DUP COMPANY EQ,0.01,1,DUPCO
0,BONDXX,N1,SOME BOND,0.01,1,BOND1
'''
FNO_HEAD = "Token,InstrumentName,ShortName,Series,ExpiryDate,StrikePrice,OptionType,LotSize,CompanyName,ExchangeCode\n"
FNO_A = FNO_HEAD + '''1,FUTIDX,NIFTY,FUTURE,29-Dec-2026,0,XX,65,NIFTY 50,NIFTY
2,OPTIDX,NIFTY,OPTION,08-Dec-2026,26000,CE,65,NIFTY 50,NIFTY
3,FUTIDX,CNXBAN,FUTURE,29-Dec-2026,0,XX,30,NIFTY BANK,BANKNIFTY
4,FUTSTK,RELIND,FUTURE,29-Dec-2026,0,XX,500,RELIANCE INDUSTRIES,RELIANCE
5,OPTSTK,RELIND,OPTION,29-Dec-2026,1400,CE,500,RELIANCE INDUSTRIES,RELIANCE
6,FUTSTK,STABAN,FUTURE,29-Dec-2026,0,XX,750,STATE BANK,SBIN
7,FUTSTK,ORPHAN,FUTURE,29-Dec-2026,0,XX,100,ORPHAN LTD,ORPHAN
8,FUTCUR,USDINR,FUTURE,29-Dec-2026,0,XX,1000,USDINR,USDINR
'''
# The BSE file: same headers, FUTIND/OPTIND labels, index codes that must not appear.
FNO_BSE = FNO_HEAD + '''9,FUTIND,BSESEN,FUTURE,25-Feb-2027,0,XX,25,BSE SENSEX,SENSEX
10,OPTIND,BSESEN,OPTION,25-Feb-2027,80000,CE,25,BSE SENSEX,SENSEX
'''
FNO_ODD = FNO_HEAD + '''1,WEIRD1,NIFTY,FUTURE,29-Dec-2026,0,XX,65,NIFTY 50,NIFTY
2,WEIRD2,RELIND,FUTURE,29-Dec-2026,0,XX,500,RELIANCE,RELIANCE
'''
EQ_B = '''short name|series|company name|exchange symbol
RELIND|EQ|RELIANCE INDUSTRIES LTD|RELIANCE
STABAN|EQ|STATE BANK OF INDIA|SBIN
'''
FNO_B = '''short name|instrument name|lot size
RELIND|FUTSTK|500
NIFTY|FUTIDX|65
'''
EQ_C = '''Token,ShortName,Series,CompanyName
2885,RELIND,EQ,RELIANCE INDUSTRIES LTD
3045,STABAN,EQ,STATE BANK OF INDIA
'''
EQ_D = '''Token,ShortName,Series,CompanyName,ExchangeCode
1,AAA,EQ,A LTD,NSE
2,BBB,EQ,B LTD,NSE
3,CCC,EQ,C LTD,NSE
'''

def write(folder, eq, fno, bse=FNO_BSE, eq_name="NSEScripMaster.txt", fno_name="FONSEScripMaster.txt"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / eq_name).write_text(eq, encoding="utf-8")
    (folder / fno_name).write_text(fno, encoding="utf-8")
    (folder / "FOBSEScripMaster.txt").write_text(bse, encoding="utf-8")
    for other in ("CDNSEScripMaster.txt", "BSEScripMaster.txt", "MCXScripMaster.txt", "MFScripMaster.txt"):
        (folder / other).write_text("x,y\n1,2\n", encoding="utf-8")

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)

    # ---- Layout A: like the real files ----
    a = tmp / "a"; write(a, EQ_A, FNO_A)
    eq, fno = master.find_files(a)
    check("equity file is the NSE one", eq.name == "NSEScripMaster.txt")
    check("F&O file is the NSE one, not the BSE one", fno.name == "FONSEScripMaster.txt")
    check("quoted headers read cleanly", master.read_headers(eq)[1:3] == ["ShortName", "Series"])
    df, log = master.build_instruments(eq, fno)
    by = df.set_index("nse_symbol")
    check("RELIANCE maps to RELIND", by.loc["RELIANCE", "breeze_code"] == "RELIND")
    check("HDFCBANK maps to the real stock, not the warrant",
          by.loc["HDFCBANK", "breeze_code"] == "HDFBAN" and "WARRANT" not in by.loc["HDFCBANK", "company_name"])
    check("warrant symbol excluded", "HDFCBANK 1461 HDFCBANK" not in by.index)
    check("bond series excluded", "BOND1" not in by.index)
    check("BE series kept", "NOFNO" in by.index)
    check("stock with F&O flagged, lot size read",
          bool(by.loc["RELIANCE", "has_fno"]) and int(by.loc["RELIANCE", "lot_size"]) == 500)
    check("second F&O stock flagged", bool(by.loc["SBIN", "has_fno"]) and int(by.loc["SBIN", "lot_size"]) == 750)
    check("stock without F&O not flagged",
          not bool(by.loc["NOFNO", "has_fno"]) and df.loc[df.nse_symbol == "NOFNO", "lot_size"].isna().all())
    check("duplicate symbol keeps EQ over BE", by.loc["DUPCO", "breeze_code"] == "DUPTWO")
    check("NSE indices detected", set(df[df.is_index].nse_symbol) == {"NIFTY", "CNXBAN"})
    check("BSE indices NOT included", "BSESEN" not in set(df.nse_symbol))
    check("index lot size read", int(by.loc["NIFTY", "lot_size"]) == 65)
    check("currency futures ignored", "USDINR" not in by.index)
    check("report flags F&O code missing from cash list", any("ORPHAN" in line for line in log))
    check("report shows instrument labels", any("FUTIDX" in line and "Instrument labels" in line for line in log))
    check("report shows index exchange codes", any("CNXBAN" in line and "BANKNIFTY" in line for line in log))
    check("report counts flagged cash stocks", any("Cash stocks flagged as F&O: 2" in line for line in log))
    check("no empty symbols or codes", (df.nse_symbol != "").all() and (df.breeze_code != "").all())

    # ---- only a BSE F&O file present: must refuse, not use it ----
    only_bse = tmp / "only_bse"; only_bse.mkdir()
    (only_bse / "NSEScripMaster.txt").write_text(EQ_A, encoding="utf-8")
    (only_bse / "FOBSEScripMaster.txt").write_text(FNO_BSE, encoding="utf-8")
    try:
        master.find_files(only_bse)
        check("BSE-only F&O refused", False)
    except master.MasterError as e:
        check("BSE-only F&O refused", "FOBSEScripMaster.txt" in str(e))

    # ---- unknown instrument labels: stop and show them ----
    odd = tmp / "odd"; write(odd, EQ_A, FNO_ODD)
    try:
        master.build_instruments(*master.find_files(odd))
        check("unknown labels stop the build", False)
    except master.MasterError as e:
        check("unknown labels stop the build and are shown", "WEIRD1" in str(e) and "Headers" in str(e))

    # ---- Layout B: pipe-delimited, spaced lower-case headers ----
    b = tmp / "b"; write(b, EQ_B, FNO_B)
    df_b, log_b = master.build_instruments(*master.find_files(b))
    check("pipe layout parsed", set(df_b.nse_symbol) >= {"RELIANCE", "SBIN", "NIFTY"})
    check("missing optional columns tolerated", int(df_b.set_index("nse_symbol").loc["NIFTY", "lot_size"]) == 65)

    # ---- Layout C: no NSE symbol column -> stop and show headers ----
    c = tmp / "c"; write(c, EQ_C, FNO_A)
    try:
        master.build_instruments(*master.find_files(c))
        check("missing symbol column stops", False)
    except master.MasterError as e:
        check("missing symbol column stops with headers shown", "Token" in str(e) and "ShortName" in str(e))

    # ---- Layout D: ExchangeCode holds 'NSE' for every row -> rejected ----
    d = tmp / "d"; write(d, EQ_D, FNO_A)
    try:
        master.build_instruments(*master.find_files(d))
        check("non-unique symbol column rejected", False)
    except master.MasterError:
        check("non-unique symbol column rejected", True)

    # ---- file-name overrides and unknown names ----
    e = tmp / "e"; write(e, EQ_A, FNO_A, eq_name="Equity.txt", fno_name="Deriv.txt")
    try:
        master.find_files(e)
        check("unknown file names reported", False)
    except master.MasterError as ex:
        check("unknown file names reported", "Equity.txt" in str(ex))
    eq2, fno2 = master.find_files(e, "Equity.txt", "Deriv.txt")
    check("override works", master.build_instruments(eq2, fno2)[0].shape[0] > 0)

    # ---- storing: verified status survives a rebuild ----
    con = duckdb.connect(":memory:")
    db.init_schema(con)
    n = master.store_instruments(con, df)
    check("stored all rows", n == len(df))
    con.execute("UPDATE instruments SET mapping_status = 'verified' WHERE nse_symbol = 'RELIANCE'")
    master.store_instruments(con, df)
    st = dict(con.execute("SELECT nse_symbol, mapping_status FROM instruments").fetchall())
    check("verified status kept after rebuild", st["RELIANCE"] == "verified")
    check("others stay unverified", st["SBIN"] == "unverified")
    df2 = df.copy(); df2.loc[df2.nse_symbol == "RELIANCE", "breeze_code"] = "RELNEW"
    master.store_instruments(con, df2)
    st = dict(con.execute("SELECT nse_symbol, mapping_status FROM instruments").fetchall())
    check("status resets when the Breeze code changes", st["RELIANCE"] == "unverified")
    con.close()

print(f"\nAll {passed} checks passed.")
