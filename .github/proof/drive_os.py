"""Runner-side: install and update plugins together with the PR's code, then check the state on disk."""
import json, os, pathlib, subprocess, sys, time

T = pathlib.Path(os.environ["RUNNER_TEMP"]).resolve()
tree = T / "tree"
WIN = os.name == "nt"
home = T / "h"
hh = home / "Local" / "hermes" if WIN else home / ".hermes"
env = dict(os.environ)
for k in ("PYTHONPATH", "VIRTUAL_ENV"):
    env.pop(k, None)
if WIN:
    env.update(LOCALAPPDATA=str(home / "Local"), APPDATA=str(home / "Roaming"), USERPROFILE=str(home), HERMES_HOME=str(hh))
    (home / "Roaming").mkdir(parents=True, exist_ok=True)
else:
    env.update(HOME=str(home), HERMES_HOME=str(hh))
env["PYTHONUTF8"] = "1"
hh.mkdir(parents=True, exist_ok=True)
cmd = (["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tree / "setup-hermes.ps1"), "-RuntimeOnly"]
       if WIN else ["./setup-hermes.sh", "--runtime-only"])
r = subprocess.run(cmd, cwd=tree, env=env, stdin=subprocess.DEVNULL, stdout=open(T / "setup.log", "wb"), stderr=subprocess.STDOUT)
print("SETUP", r.returncode, flush=True)
if r.returncode:
    print((T / "setup.log").read_text(errors="replace")[-3000:]); sys.exit(1)
b = tree / ".hermes" / "bin"
exe = next(b / n for n in ("hermes.exe", "hermes.cmd", "hermes") if (b / n).exists())
subprocess.run([str(exe), "plugins", "list"], env=env, cwd=T, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
time.sleep(100)  # the default plugins finish in the background

fix = T / "fix"
for name, dep in {**{d: d for d in ("cowsay", "pyfiglet", "art", "inflect", "num2words")}, "conflict": "httpx==0.20.0"}.items():
    p = fix / f"dep-{name}"
    p.mkdir(parents=True)
    (p / "plugin.yaml").write_text(f'name: dep-{name}\nversion: "1.0.0"\ndescription: fixture\npython_dependencies:\n  - {dep}\n')
    (p / "__init__.py").write_text("def register(ctx):\n    pass\n")
    for a in (["init", "-q"], ["add", "."], ["-c", "user.name=f", "-c", "user.email=f@f", "commit", "-qm", "x"]):
        subprocess.run(["git", *a], cwd=p, check=True)

vs = sorted(hh.glob("installs/*/environments/*/venv/" + ("Scripts/python.exe" if WIN else "bin/python")), key=lambda p: p.stat().st_mtime)
probe = T / "probe.py"
probe.write_text(r'''
import sys, time, json, traceback
sys.path.insert(0, sys.argv[1]); FIX = sys.argv[2]
import hermes_bootstrap
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from hermes_cli import plugins_cmd as pc
import hermes_cli.plugins_auto_update as au
D = Path(pc._plugins_dir()); bad = []
def check(label, want_ok, got):
    ok = want_ok == got
    print("CHECK", "ok  " if ok else "FAIL", label, "" if ok else f"want={want_ok} got={got}", flush=True)
    if not ok: bad.append(label)
def enabled():
    from pm.plugins_state import read_home_selection
    from hermes_constants import get_hermes_home
    return set(((read_home_selection(get_hermes_home()) or {}).get("plugins") or {}).get("enabled") or ())
def inst(n):
    t = time.time()
    try:
        r = (pc.dashboard_install_plugin(f"file://{FIX}/{n}", force=False, enable=True) if n.startswith("dep-")
             else pc.dashboard_install_plugin("", force=False, enable=True, catalog_name=n))
        ok, err = bool(r.get("ok") and r.get("enabled")), str(r.get("error") or r.get("warnings") or "")[:300]
    except BaseException as e:
        ok, err = False, repr(e)[:400]
    print(f"   {n:18} ok={ok} {time.time()-t:5.1f}s {err}", flush=True)
    return ok
def together(label, names, par=True):
    t = time.time()
    with ThreadPoolExecutor(len(names) if par else 1) as p: res = dict(zip(names, p.map(inst, names)))
    print(f"TIME {sys.platform} {label} {time.time()-t:.1f}s", flush=True)
    return res
def rm(names):
    for n in names:
        r = pc.dashboard_remove_user_plugin(n, force=True)
        if not r.get("ok"): print("   rm", n, r, flush=True); bad.append("rm " + n)
def sync():
    from pm.client import sync_venv; sync_venv(explicit=True)
def clean(label):
    left = [p.name for p in D.iterdir() if p.name.startswith((".install-", ".update-", ".staged"))]
    check(label + ": no leftovers", [], left)
DEPS = ["dep-" + d for d in ("cowsay", "pyfiglet", "art", "inflect", "num2words")]
CAT = ["meshy", "spotify", "tldr", "feishu", "homeassistant"]
r = together("deps-together", DEPS); check("5 dependency plugins together", {n: True for n in DEPS}, r)
check("   all enabled", True, set(DEPS) <= enabled()); clean("deps"); rm(DEPS); sync()
r = together("deps-one-by-one", DEPS, False); check("same 5 one by one", True, all(r.values())); rm(DEPS); sync()
g = ["dep-cowsay", "dep-conflict", "dep-art", "dep-inflect"]
r = together("with-a-conflict", g); check("only the conflicting one refused", {n: n != "dep-conflict" for n in g}, r)
check("   conflict not enabled", False, "dep-conflict" in enabled())
rm([n for n in g if (D / n).exists()]); sync()
r = together("catalog-together", CAT); check("5 catalog plugins together", {n: True for n in CAT}, r); clean("catalog")
OLD = "0" * 40; UPD = CAT + ["weixin", "qqbot", "google"]
UPD = [n for n in UPD if (D / n).is_dir()]
def age():
    m = D / ".install-metadata.json"; j = json.loads(m.read_text(encoding="utf-8"))
    for n in UPD:
        e = j[n]; e["revision"] = OLD
        if isinstance(e.get("catalog"), dict): e["catalog"].update(pin=OLD, sha=OLD)
        s = D / n / ".hermes-catalog.json"
        if s.is_file():
            c = json.loads(s.read_text(encoding="utf-8")); c.update({k: OLD for k in ("sha", "pin") if k in c}); s.write_text(json.dumps(c), encoding="utf-8")
        (D / n / "zz-old.md").write_text("old")
    m.write_text(json.dumps(j, indent=2, sort_keys=True) + "\n", encoding="utf-8")
for i, at_once in enumerate((4, 1, 4, 1)):
    au._UPDATES_AT_ONCE = at_once; age(); t = time.time(); o = au.update_all_unattended()
    print(f"TIME {sys.platform} update-{len(UPD)}-plugins at_once={at_once} {time.time()-t:.1f}s", flush=True)
    st = {r["name"]: r["status"] for r in o["results"]}
    check(f"update all at_once={at_once}", {n: "updated" for n in UPD}, st)
    if set(st.values()) != {"updated"}: print("   ", o["results"], o["skipped"], flush=True)
    check("   old files gone", [], [n for n in UPD if (D / n / "zz-old.md").exists()])
    j = json.loads((D / ".install-metadata.json").read_text(encoding="utf-8"))
    check("   every revision recorded", [], [n for n in UPD if j[n]["revision"] == OLD])
clean("update"); check("   still enabled", True, set(CAT) <= enabled())
print("SUMMARY", sys.platform, "ALL GOOD" if not bad else f"BAD: {bad}", flush=True); sys.exit(bool(bad))
''', encoding="utf-8")
arg = "/" + fix.as_posix() if WIN else fix.as_posix()
sys.exit(subprocess.run([str(vs[-1]), str(probe), str(tree), arg], env=env, cwd=T, stdin=subprocess.DEVNULL, timeout=2400).returncode)
