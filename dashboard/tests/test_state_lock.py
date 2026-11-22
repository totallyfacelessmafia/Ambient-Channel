"""Run: .venv/bin/python dashboard/tests/test_state_lock.py

Two processes writing projects.json at once (the server and a script) must
not crash or lose each other's updates. On 2026-10-27 a shared temp file
name made one process's save fail mid-upload. Sandboxed: a temp store."""
import json, multiprocessing as mp, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-state-lock-"))
print("sandbox:", tmp)

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

N = 150

def writer(store, pid, key, out):
    import state
    state._PROJECTS_FILE = Path(store)
    errors = 0
    for i in range(N):
        try:
            state.update_project(pid, **{key: i})
            state.set_progress(pid, i % 100)
        except Exception:
            errors += 1
    out.put(errors)

if __name__ == "__main__":
    import state
    state._PROJECTS_FILE = tmp / "projects.json"
    pid = state.create_project()["id"]
    out = mp.Queue()
    procs = [mp.Process(target=writer, args=(str(state._PROJECTS_FILE), pid, k, out)) for k in ("count_a", "count_b", "count_c")]
    for p in procs: p.start()
    for p in procs: p.join()
    errors = [out.get() for _ in procs]
    check("three processes writing at once raise no errors", errors == [0, 0, 0], errors)
    data = json.loads(state._PROJECTS_FILE.read_text())
    proj = data["projects"][pid]
    check("no update is lost: every writer's last value is there",
          proj.get("count_a") == N - 1 and proj.get("count_b") == N - 1 and proj.get("count_c") == N - 1,
          {k: proj.get(k) for k in ("count_a", "count_b", "count_c")})
    check("the store is still valid JSON with the project", pid in data["projects"])
    check("no temp files are left behind", not list(tmp.glob("*.tmp")), list(tmp.glob("*.tmp")))
    print(f"\nall {passed} checks passed")
