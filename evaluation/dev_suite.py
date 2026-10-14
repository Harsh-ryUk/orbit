"""Development suite in parallel: the 12 original scenarios + the 81 scenarios of the first held-out set (now development data,
because the system was changed after seeing them). `python -m evaluation.dev_suite [--set dev|burned|all] [--cfg key=value ...]`
Not held-out evidence. Use it to iterate; get a held-out number only from a fresh set."""
import argparse
import json
from multiprocessing import Pool

from .heldout import summarize


def _scenarios(which):
    from .heldout2_scenarios import SCENARIOS as set2
    from .heldout_scenarios import SCENARIOS as burned
    from .scenarios import SCENARIOS as dev
    return {"dev": dev, "burned": burned, "set2": set2, "all": dev + burned + set2}[which]


def _work(args):
    which, i, cfg = args
    from .run import run_one
    sc = _scenarios(which)[i]
    try:
        return run_one(sc, cfg=cfg)
    except Exception as e:
        return dict(name=sc.name, group=sc.group, detected=True, final="ERROR", expected="RECOVERED" if sc.fix else "ESCALATED", handled=False,
                    n_wrong=0, n_actions=0, rca_ok=None, error=f"{type(e).__name__}: {str(e)[:100]}")


def run(which="all", cfg=None, workers=7):
    n = len(_scenarios(which))
    with Pool(workers) as p:
        return p.map(_work, [(which, i, cfg or {}) for i in range(n)])


def parse(v):
    try:
        return json.loads(v)
    except ValueError:
        return v


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="all")
    ap.add_argument("--cfg", nargs="*", default=[])
    ap.add_argument("--out", default=None, help="write the raw runs (with hypotheses) as JSON")
    a = ap.parse_args()
    cfg = {k: parse(v) for k, v in (x.split("=") for x in a.cfg)}
    rs = run(a.set, cfg)
    if a.out:
        json.dump(rs, open(a.out, "w"), default=str)
    print("cfg:", cfg)
    for k, v in summarize(rs).items():
        print(f"  {k}: {v}")
    bad = [r for r in rs if not r["handled"]]
    print(f"  failures ({len(bad)}):", ", ".join(f"{r['name'].replace('h_', '')}[{r.get('final')}]" for r in bad))
