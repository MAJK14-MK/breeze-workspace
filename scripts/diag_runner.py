import subprocess, sys, tempfile, os
from pathlib import Path
print("python", sys.version.split()[0], "| default file encoding:", __import__("locale").getpreferredencoding(False))
tmp = Path(tempfile.mkdtemp())
src = "import sys\nprint('line 0', flush=True)\nprint('\u00e9 \u00fc \u00f1 unicode', flush=True)\nsys.exit(3)\n"
(tmp / "a_cp1252.py").write_text(src)                               # what my test did: the machine's default encoding
(tmp / "b_utf8.py").write_text(src, encoding="utf-8")               # the same text saved as UTF-8
(tmp / "c_ascii.py").write_text("import sys\nprint('line 0', flush=True)\nprint('\\u00e9 \\u00fc \\u00f1 unicode', flush=True)\nsys.exit(3)\n")   # the accents written as escapes: a pure ASCII file
env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
for name in ("a_cp1252.py", "b_utf8.py", "c_ascii.py"):
    p = subprocess.run([sys.executable, "-u", str(tmp / name)], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    print(f"{name}: exit {p.returncode} | stdout {p.stdout.strip().splitlines()} | stderr last line: {(p.stderr.strip().splitlines() or [''])[-1][:100]}")