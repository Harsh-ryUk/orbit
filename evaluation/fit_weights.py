"""Fit the hypothesis-test weights from labelled incidents, as a MAP estimate centred on the hand-set weights.
   python -m evaluation.fit_weights RUNS.json [--train dev,burned] [--test set2] [--out orbit/weights.json]

Each incident's hypotheses are scored as sum(test weights); confidence = softmax over hypotheses (including the null "unknown").
A weight is learned per (category | prediction | holds or fails). The Gaussian prior around the hand weights (sigma SIGMA) means a weight only
moves where the data clearly disagrees. Without --out it just reports train/test accuracy of hand vs learned weights on the chosen split,
using the stored tests (no re-simulation), so the generalisation gap is visible before anything is adopted.
"""
import argparse
import json
from collections import defaultdict

import torch

SIGMA = 1.0     # prior sd around the hand weight; smaller = trust the hand weights more
SET_OF = None   # filled per run: scenario name -> set tag


def key(cat, t):
    return f"{cat}|{t['prediction']}|{'+' if t['weight'] > 0 else '-'}"


def load(path):
    rs = json.load(open(path))
    items = []
    for r in rs:
        if r.get("control") or not r.get("detected") or not r.get("hyps"):
            continue
        if r.get("expected") == "RECOVERED" and not r.get("truth"):
            continue   # fixable out-of-distribution fault: no category label
        tag = "set2" if r["name"].startswith("h2_") else "burned" if r["name"].startswith("h_") else "dev"
        items.append(dict(name=r["name"], set=tag, truth=r["truth"], hyps=r["hyps"]))
    return items


def build(items, theta0=None):
    keys, init = {}, defaultdict(list)
    for it in items:
        for h in it["hyps"]:
            for t in h["tests"]:
                if t["weight"] and t["prediction"] != "similar past incident":
                    init[key(h["category"], t)].append(t["weight"])
    return {k: sum(v) / len(v) for k, v in init.items()}


def tensors(items, th0, idx):
    X = []
    for it in items:
        rows = []
        for h in it["hyps"]:
            ks = [idx[key(h["category"], t)] for t in h["tests"] if t["weight"] and key(h["category"], t) in idx]
            fixed = sum(t["weight"] for t in h["tests"] if not (t["weight"] and key(h["category"], t) in idx))
            rows.append((ks, fixed, h["category"]))
        X.append(rows)
    return X


def scores(theta, rows):
    return torch.stack([theta[ks].sum() + fixed if ks else torch.tensor(float(fixed)) for ks, fixed, _ in rows])


def accuracy(items, X, theta):
    ok = 0
    for it, rows in zip(items, X):
        top = rows[int(torch.argmax(scores(theta, rows)))][2]
        ok += top in it["truth"]
    return ok / max(len(items), 1)


def fit(train, th0, idx, steps=200):
    Xt = tensors(train, th0, idx)
    base = torch.tensor([th0[k] for k in idx])
    theta = base.clone().requires_grad_(True)
    opt = torch.optim.LBFGS([theta], lr=0.5, max_iter=steps, line_search_fn="strong_wolfe")

    def closure():
        opt.zero_grad()
        nll = 0
        for it, rows in zip(train, Xt):
            lp = torch.log_softmax(scores(theta, rows), 0)
            mask = torch.tensor([r[2] in it["truth"] for r in rows])
            nll = nll - torch.logsumexp(lp[mask], 0) if mask.any() else nll
        loss = nll + ((theta - base) ** 2).sum() / (2 * SIGMA ** 2)
        loss.backward()
        return loss
    opt.step(closure)
    return theta.detach(), base


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("runs")
    ap.add_argument("--train", default="dev,burned,set2")
    ap.add_argument("--test", default="")
    ap.add_argument("--sigma", type=float, default=SIGMA)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    SIGMA = a.sigma
    items = load(a.runs)
    tr = [i for i in items if i["set"] in a.train.split(",")]
    te = [i for i in items if i["set"] in a.test.split(",")] if a.test else []
    th0 = build(items)
    idx = {k: n for n, k in enumerate(sorted(th0))}
    theta, base = fit(tr, th0, idx)
    Xtr, Xte = tensors(tr, th0, idx), tensors(te, th0, idx)
    print(f"sigma={SIGMA} train n={len(tr)} ({a.train}): top-1 root cause hand {accuracy(tr, Xtr, base):.1%} -> learned {accuracy(tr, Xtr, theta):.1%}")
    if te:
        print(f"           test  n={len(te)} ({a.test}): hand {accuracy(te, Xte, base):.1%} -> learned {accuracy(te, Xte, theta):.1%}")
    moved = sorted(((abs(float(theta[idx[k]] - base[idx[k]])), k, float(base[idx[k]]), float(theta[idx[k]])) for k in idx), reverse=True)[:6]
    for d, k, b, t in moved:
        print(f"   moved {b:+.2f} -> {t:+.2f}  {k[:90]}")
    if a.out:
        json.dump({k: round(float(theta[i]), 4) for k, i in idx.items()}, open(a.out, "w"), indent=1, sort_keys=True)
        print("wrote", a.out, len(idx), "weights")
