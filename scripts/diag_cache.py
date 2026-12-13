import sys, tempfile, traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(Path(__file__).resolve().parent))
import pandas as pd, pyarrow
print("python", sys.version.split()[0], "| pandas", pd.__version__, "| pyarrow", pyarrow.__version__)
import fno_test_world as W
from core import fno_engine as E, fno_features as FF

def diff(a, b, label):
    if a.equals(b):
        print(f"{label}: identical"); return
    print(f"{label}: DIFFERENT")
    if list(a.columns) != list(b.columns):
        print("   column lists differ:", list(a.columns), list(b.columns)); return
    if len(a) != len(b):
        print("   row counts differ:", len(a), len(b)); return
    for c in a.columns:
        if str(a[c].dtype) != str(b[c].dtype):
            print(f"   {c}: dtype {a[c].dtype} vs {b[c].dtype}")
        elif not a[c].equals(b[c]):
            print(f"   {c}: same dtype, {int((a[c].astype(str) != b[c].astype(str)).sum())} value(s) differ")

w = W.make_world(11, True, n_sym=3, n_days=40)
calls = []
real = E.daily_metrics
def spy(chains, *a, **k):
    calls.append(len(chains.groupby(["symbol", "date"])))
    return real(chains, *a, **k)
E.daily_metrics = spy
cf = Path(tempfile.mkdtemp()) / "cache" / "dm.parquet"
try:
    plain = FF.daily_table(w["chains"], w["futures"]); calls.clear()
    c1 = FF.daily_table(w["chains"], w["futures"], cache_file=cf); n1 = list(calls); calls.clear()
    c2 = FF.daily_table(w["chains"], w["futures"], cache_file=cf); n2 = list(calls)
except Exception:
    traceback.print_exc(); raise SystemExit(1)
finally:
    E.daily_metrics = real
print("first call worked out (expect [120]):", n1)
print("cache file exists (expect True):", cf.exists())
print("second call worked out (expect []):", n2)
diff(plain, c1, "no cache vs first cached call")
diff(plain, c2, "no cache vs second cached call")
if cf.exists():
    print("cache file column types:"); print(pd.read_parquet(cf).dtypes.to_string())