"""Evidence collection: anomaly rules, metrics agent, deployment agent, timeline."""
import re
from collections import Counter
from statistics import mean, median

from .store import redact

# metric -> (breach(v, baseline), healthy(v, baseline)). Healthy has hysteresis vs breach.
RULES = {
    "error_rate": (lambda v, b: v > max(0.05, b * 3), lambda v, b: v < max(b * 1.5, 0.03)),
    "p95_latency": (lambda v, b: v > max(b * 2, b + 0.15), lambda v, b: v < max(b * 1.3, b + 0.1)),
    "cpu": (lambda v, b: v > 0.9, lambda v, b: v < 0.8),
    "memory": (lambda v, b: v > 0.9, lambda v, b: v < 0.8),
    "db_pool": (lambda v, b: v > 0.85, lambda v, b: v < 0.8),
    "cache_hit": (lambda v, b: v < 0.5, lambda v, b: v > 0.7),
    "dep_error_rate": (lambda v, b: v > 0.1, lambda v, b: v < 0.05),
    "upstream_latency": (lambda v, b: v > 0.5, lambda v, b: v < 0.2),
    "redis_up": (lambda v, b: v < 0.5, lambda v, b: v > 0.5),
}


def baseline(target, key):
    """Median of history older than `baseline_exclude` seconds (target attr, default 600); None if the series has no history.
    ponytail: real deployments want same-hour-last-week, not a trailing window."""
    hist = target.history()
    t_end = target.now() - getattr(target, "baseline_exclude", 600)
    vals = [m[key] for t, m in hist if t < t_end and key in m] or [m[key] for _, m in hist if key in m]
    return median(vals) if vals else None


def smoothed(target, window=30):
    """Per-metric median over the last `window` seconds of history: one noisy sample must not flip a verdict
    (what an alerting rate-window does). Falls back to the instantaneous reading when there is no history yet."""
    now = target.now()
    recent = [m for t, m in target.history() if t >= now - window]
    if not recent:
        return target.metrics()
    return {k: median(m[k] for m in recent if k in m) for k in recent[-1]}


def metrics_agent(target):
    """Return anomalous (service, metric) pairs with baseline, current (smoothed) value and onset time."""
    out = []
    hist = target.history()
    for key, cur in smoothed(target).items():
        rule = RULES.get(key[1])
        if not rule:
            continue
        b = baseline(target, key)
        if b is None or not rule[0](cur, b):
            continue
        onset, misses = hist[-1][0], 0
        for t, m in reversed(hist):
            if key in m and not rule[0](m[key], b):
                misses += 1
                if misses >= 3:   # tolerate one or two noisy samples inside a breach
                    break
                continue
            misses = 0
            onset = t
        out.append(dict(service=key[0], metric=key[1], baseline=b, current=cur, onset=onset))
    return sorted(out, key=lambda a: a["onset"])


_SLO_METRICS = {"error_rate", "p95_latency"}


def _trend_windows(target):
    now = target.now()
    rows = target.history()
    return ([values for ts, values in rows if now - 50 <= ts <= now - 25],
            [values for ts, values in rows if now - 20 <= ts <= now])


def _trend(windows, key):
    earlier, recent = ([values[key] for values in window if key in values] for window in windows)
    return (median(earlier), median(recent)) if min(len(earlier), len(recent)) >= 2 else None


def diagnosis_scope(target, anomalies, incident_service):
    """Set aside a fading service only when a competing SLO breach is still persisting."""
    slo = [a for a in anomalies if a["service"] != "redis" and a["metric"] in _SLO_METRICS]
    focus = slo[0]["service"] if slo else incident_service
    services = {a["service"] for a in slo}
    if len(services) < 2:
        return focus, anomalies, set()

    windows = _trend_windows(target)
    recovering, persistent = set(), set()
    services_with_resource_breaches = {a["service"] for a in anomalies if a["metric"] not in _SLO_METRICS}
    for service in services:
        directions = []
        for a in (a for a in slo if a["service"] == service):
            observed = _trend(windows, (service, a["metric"]))
            if observed is None:
                directions.append("unknown")
                continue
            earlier, recent = observed
            previous_excess = earlier - a["baseline"]
            recent_excess = recent - a["baseline"]
            if previous_excess > 0 and recent_excess <= .7 * previous_excess:
                directions.append("recovering")
            elif RULES[a["metric"]][0](recent, a["baseline"]) and recent_excess >= .9 * previous_excess:
                directions.append("persistent")
            else:
                directions.append("unknown")
        if service not in services_with_resource_breaches and all(direction == "recovering" for direction in directions):
            recovering.add(service)
        if "persistent" in directions:
            persistent.add(service)
    if not recovering or not persistent:
        return focus, anomalies, set()
    focus = next(a["service"] for a in slo if a["service"] in persistent) if focus in recovering else focus
    return focus, [a for a in anomalies if a["service"] not in recovering], recovering


def approaching_saturation(target, service, anomalies):
    """Offer diagnostic evidence for a rising local resource before it breaches."""
    now = target.now()
    if not any(a["service"] == service and a["metric"] in _SLO_METRICS and now - a["onset"] >= 50
               for a in anomalies):
        return []
    windows = _trend_windows(target)
    breached = {a["metric"] for a in anomalies if a["service"] == service}
    evidence = []
    for metric in ("cpu", "memory"):
        if metric in breached:
            continue
        key = (service, metric)
        observed = _trend(windows, key)
        if observed is None:
            continue
        earlier, recent = observed
        if recent >= .8 and recent - earlier >= .08:
            evidence.append(dict(service=service, metric=metric, baseline=earlier, current=recent,
                                 provisional=True))
    return evidence


def deployment_agent(target, onset, window=1800):
    """Changes (deploys/config) in the `window` seconds before `onset`, with correlation strength."""
    out = []
    active = [c for c in target.changes() if not c.get("rolled_back")]
    affected = {c["service"] for c in active if c["kind"] == "deploy" and 0 <= onset - c["t"] <= window}
    for c in active:
        delta = onset - c["t"]
        # Keep later deployments in the lineage even when they cannot explain
        # onset. A rollback across them needs evidence that the fault persists.
        if -60 <= delta <= window or (delta < 0 and c["kind"] == "deploy" and c["service"] in affected):
            correlation = "AFTER_ONSET" if delta < 0 else "HIGH" if delta <= 900 else "MEDIUM"
            out.append({**c, "delta_s": delta, "correlation": correlation})
    return out


def fmt(a):
    return f"{a['service']}.{a['metric']} {a['baseline']:.3g} -> {a['current']:.3g}"


_VAR = re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{8,}\b|\d+(?:\.\d+)?")


def _tmpl(msg):
    return _VAR.sub("<n>", msg)


def _log_signature(record):
    fact = record.get("evidence", {})
    identity = tuple(sorted((key, value) for key, value in fact.items() if key not in {"quantity", "wait_ms", "held_pct"}))
    return record["service"], _tmpl(record["msg"]), identity


def log_agent(target, onset):
    """Group WARN+ logs around the incident into signatures (variable parts stripped); flag ones unseen in the baseline."""
    now = target.now()
    seen = {_log_signature(l) for l in target.logs(onset - 330, onset - 30)}
    groups = {}
    for l in target.logs(onset - 30, now):
        if l["level"] == "INFO":
            continue
        signature = _log_signature(l)
        g = groups.setdefault((l["level"], signature), dict(service=l["service"], level=l["level"], template=signature[1], count=0,
                              first_seen=l["t"], sample=redact(l["msg"]), is_new=signature not in seen))
        if "evidence" in l:
            g["evidence"] = l["evidence"]
        g["count"] += 1
    return sorted(groups.values(), key=lambda g: -g["count"])


def _span_service(trace, span):
    # Simulator spans inherit their trace's service; OTLP spans carry ownership.
    return span.get("service", trace.get("service"))


def _span_stats(traces, service=None):
    st = {}
    for tr in traces:
        for i, sp in enumerate(tr["spans"]):
            if service is not None and _span_service(tr, sp) != service:
                continue
            root = i == 0 if service is None else sp["kind"] == "server"
            d = st.setdefault(sp["name"], dict(kind=sp["kind"], root=root, durs=[], errs=0, sample=None))
            d["durs"].append(sp["dur"])
            fact = sp.get("evidence")
            if fact and fact["kind"] == "release.path":
                d.setdefault("release_paths", set()).add((fact["release"], fact["operation"]))
            if sp["err"]:
                d["errs"] += 1
                d["sample"] = sp["err"]
                if "evidence" in sp:
                    d["evidence"] = sp["evidence"]
    return st


def _error_spans(stats, service):
    return [dict(service=service, name=n, kind=d["kind"], rate=d["errs"] / len(d["durs"]), sample=d["sample"],
                 **({"evidence": d["evidence"]} if "evidence" in d else {}))
            for n, d in stats.items() if not d["root"] and d["errs"] / len(d["durs"]) >= 0.2]


def fault_service(service, anomalies, summary):
    """Follow a unique downstream resource failure corroborated by its own metrics.

    A failed outbound call or a slow span alone does not establish fault ownership.
    Ambiguous failures and services without matching telemetry retain the current focus.
    """
    if not summary:
        return service
    metrics = {(a["service"], a["metric"]) for a in anomalies}

    def corroborated(span):
        metric = {"db": "db_pool", "cache": "cache_hit"}.get(span["kind"])
        return metric is not None and (span["service"], metric) in metrics

    if any(corroborated(e) for e in summary["error_spans"]):
        return service  # a local resource failure also exists; fix it before switching
    owners = {e["service"] for e in summary.get("downstream_failures", []) if corroborated(e)}
    return next(iter(owners)) if len(owners) == 1 else service


def trace_agent(target, service, onset, changes=()):
    """Compare traces since onset with the pre-incident baseline: new operations, the latency bottleneck,
    failing spans, and a representative failing request path. None when there are no traces to compare."""
    now = target.now()
    cur = target.traces(onset, now, service)
    base = target.traces(onset - 360, onset - 60, service)
    if not cur or not base:
        return None
    c, b = _span_stats(cur, service), _span_stats(base, service)
    root = next((n for n, d in c.items() if d["root"]), None)
    if root is None or not b:
        return None  # no attributable local server/baseline: avoid borrowing another service's evidence
    root_delta = mean(c[root]["durs"]) - mean(b[root]["durs"]) if root in b else 0
    deltas = {n: mean(d["durs"]) - mean(b[n]["durs"]) for n, d in c.items() if n in b and not d["root"]}
    bn = max(deltas, key=deltas.get) if deltas and max(deltas.values()) > 0.05 else None   # no span got meaningfully slower: no bottleneck
    errors = _error_spans(c, service)
    local = [[sp for sp in tr["spans"] if _span_service(tr, sp) == service] for tr in cur]
    failing = next((spans for spans in reversed(local) if any(sp["kind"] == "server" and sp["err"] for sp in spans)), [])
    path = [sp["name"] for sp in failing if sp["err"] or sp["kind"] == "server"]
    # A service-filtered Tempo search can return a whole trace rooted at a caller.
    # Without parent IDs, only root-owned traces prove that other services are downstream.
    rooted = [tr for tr in cur if tr["spans"] and _span_service(tr, tr["spans"][0]) == service]
    owners = {_span_service(tr, sp) for tr in rooted for sp in tr["spans"]} - {service, None, "?"}
    downstream = [e for owner in sorted(owners) for e in _error_spans(_span_stats(rooted, owner), owner)]
    new_ops = sorted(set(c) - set(b))
    slow_new_internal = [name for name in new_ops if c[name]["kind"] == "internal" and not c[name]["root"]
                         and root_delta > .15 and mean(c[name]["durs"]) >= max(.15, .5 * root_delta)]
    # A slow operation can carry a repeated diagnostic even when too few
    # requests fail for it to qualify as a representative error span.
    slow_failure_samples = {name: redact(c[name]["sample"]) for name in slow_new_internal if c[name]["errs"] >= 2}
    release_paths = {(release, operation) for name in slow_new_internal for release, operation in c[name].get("release_paths", ())
                     if operation == name}
    release_checkouts = []
    deployments = [change for change in changes if change["service"] == service and change["kind"] == "deploy"]
    get_checkouts = getattr(target, "release_checkouts", None)
    if len(deployments) == 1 and get_checkouts:
        release = deployments[0]
        if release["delta_s"] >= 0:
            observed = get_checkouts(max(onset, now - 90), now, service)
            counts = Counter(fact["operation"] for fact in observed if fact["release"] == release["ref"] and fact["operation"] not in b)
            release_checkouts = [dict(release=release["ref"], operation=operation, count=count)
                                 for operation, count in sorted(counts.items()) if count >= 2]
            release_paths.update((case["release"], case["operation"]) for case in release_checkouts)
            new_ops = sorted(set(new_ops) | {case["operation"] for case in release_checkouts})
    return dict(service=service, n_traces=len(cur), new_ops=new_ops, error_spans=errors, path=path,
                slow_new_internal=slow_new_internal, slow_failure_samples=slow_failure_samples, downstream_failures=downstream,
                release_paths=[dict(release=release, operation=operation) for release, operation in sorted(release_paths)],
                release_checkouts=release_checkouts,
                bottleneck=dict(service=service, name=bn, kind=c[bn]["kind"], delta=deltas[bn], share=deltas[bn] / root_delta if root_delta > 0.05 else 0) if bn else None)


def timeline(anoms, changes, now, logs=()):
    ev = [(c["t"], f"{c['kind']} {c['service']} {c['previous']} -> {c['ref']}") for c in changes]
    ev += [(a["onset"], "anomaly " + fmt(a)) for a in anoms]
    ev += [(g["first_seen"], f"new log signature on {g['service']}: {g['template']}") for g in logs if g["is_new"]]
    ev.append((now, "incident detected"))
    return [dict(t=t, event=e) for t, e in sorted(ev)]


def detect(target, sustain=60):
    """Trigger (like Prometheus `for:`): sustained for `sustain` seconds so slower-moving symptoms surface before we investigate.
    1. a user-facing service breaching error rate or latency (the SLO signal), else
    2. a monitored component being down (redis_up) even though callers mask it with a fallback, so no SLO is breached.
    Returns (service, reason) or None. For (2) the incident is opened on the service that lost its cache, else the first service."""
    anoms = [a for a in metrics_agent(target) if target.now() - a["onset"] >= sustain]
    slo = [a for a in anoms if a["service"] != "redis" and a["metric"] in ("error_rate", "p95_latency")]
    if slo:
        return slo[0]["service"], fmt(slo[0])
    down = next((a for a in anoms if a["metric"] == "redis_up"), None)
    if down:
        hit = next((a for a in anoms if a["metric"] == "cache_hit"), None)
        return (hit["service"] if hit else next(x for x in target.services if x != "redis")), fmt(down)
    return None


def brief(service, trigger, anoms, changes, logs, tr, hyps=None, limit=1400):
    """Plain-text incident summary for text decision models. Hypotheses go early so truncation (Laya's English
    checkpoint reads 512 tokens) drops traces before it drops the diagnosis. Pass hyps=None to omit them."""
    L = [f"Incident on {service}. Alert: {trigger}."]
    if hyps:
        L.append("Hypotheses: " + ", ".join(f"{h['category']} {h['confidence']:.0%}" for h in hyps[:3]) + ".")
    if anoms:
        L.append("Metrics: " + "; ".join(fmt(a) for a in anoms[:6]) + ".")
    L.append("Recent changes: " + "; ".join(f"{c['kind']} {c['service']} {c['previous']} -> {c['ref']} {c['delta_s']:.0f}s before onset"
                                            for c in changes[:3]) + "." if changes else "No recent deployments or config changes.")
    if logs:
        L.append("Errors: " + "; ".join(f"{g['service']} x{g['count']} {g['template']}" for g in logs[:3]) + ".")
    if tr:
        bn = tr["bottleneck"]
        L.append(f"Traces: failing path {' -> '.join(tr['path']) or 'none'}; bottleneck {bn['name'] if bn else 'none'}; "
                 f"new operations {', '.join(tr['new_ops']) or 'none'}.")
    return " ".join(L)[:limit]
