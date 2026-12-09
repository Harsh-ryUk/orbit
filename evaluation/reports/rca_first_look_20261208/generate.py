"""Generate 100 new labeled faults using the ORBIT simulator's FaultSpec contract."""

import argparse
import json
import random
from pathlib import Path


SERVICES = ("orders", "payments", "users")
GROUPS = ("single_fault", "benign_release", "sparse_logs", "transient_distractor")
SEED = 20261208

# Each profile describes an injected mechanism. Its label and acceptable remedy
# are separate from the evidence that the simulator exposes to ORBIT.
PROFILES = {
    "deployment": (
        ("invoice_decoder", {"error_rate": .42, "p95_latency": 1.8},
         "BillingEnvelope.decode rejects missing currency_code after rollout of version {release}",
         ("BillingEnvelope.decode", "internal", .8, "schema revision rejects previously valid payload")),
        ("query_fanout", {"error_rate": .35, "p95_latency": 2.5, "db_pool": .99},
         "SegmentIndex.expand introduced by version {release} pins a connection across each fanout",
         ("SegmentIndex.expand", "internal", 1.6, "fanout exceeds checkout budget")),
        ("retained_render_tree", {"error_rate": .27, "p95_latency": 2.1, "memory": .98},
         "version {release} introduced RenderArchive.save which retains finished render trees",
         ("RenderArchive.save", "internal", 1.2, "release render archive has no eviction")),
    ),
    "configuration": (
        ("dispatch_timeout", {"error_rate": .37, "p95_latency": 1.8},
         "request reached configured timeout=0.40s while dispatch was in progress",
         ("UpstreamDispatch.send", "external", .4, "ReadTimeout at configured timeout=0.40s")),
        ("checkout_budget", {"error_rate": .34, "p95_latency": 1.7, "db_pool": .95},
         "checkout wait exceeded effective timeout=0.10s",
         ("HikariPool.getConnection", "db", .1, "connection checkout exceeded timeout=0.10s")),
        ("response_budget", {"error_rate": .40, "p95_latency": 2.4, "dep_error_rate": .22},
         "caller terminated the response after the configured timeout=0.75s elapsed",
         ("ResponseReader.awaitHeaders", "external", .75, "ReadTimeout timeout=0.75s")),
    ),
    "database": (
        ("abandoned_checkout", {"error_rate": .40, "p95_latency": 2.2, "db_pool": .99},
         "local pool inventory: request context closed and 9 connections remain borrowed",
         ("pgxpool.Acquire", "db", 1.3, "checkout timed out waiting for a connection")),
        ("cancelled_borrowers", {"error_rate": .34, "p95_latency": 2.5, "db_pool": .99},
         "completed borrower census: 7 abandoned connections from cancelled requests, none returned",
         ("HikariPool.getConnection", "db", 1.6, "all pooled connections are checked out")),
        ("remote_primary_lock", {"error_rate": .42, "p95_latency": 2.7, "db_pool": .94},
         "primary database lock wait on ledger reconciliation transaction",
         ("LedgerStore.execute", "db", 2.0, "lock wait on remote database primary")),
    ),
    "memory": (
        ("retained_import_rows", {"error_rate": .37, "p95_latency": 2.0, "memory": .99},
         "heap profile: local worker registry retains import rows after the owning requests completed",
         ("ImportJournal.flush", "internal", 1.3, "allocator cannot reserve new request pages")),
        ("retained_quote_buffers", {"error_rate": .28, "p95_latency": 1.8, "memory": .98},
         "process heap roots: completed quote jobs retain buffers in the worker cache",
         ("QuoteBuffer.release", "internal", .9, "payload finalizer cannot allocate")),
        ("active_export_memory", {"error_rate": .36, "p95_latency": 2.0, "memory": .99},
         "live export owners are running; active work accounts for the memory budget",
         ("ExportSerializer.encode", "internal", 1.1, "allocation limit reached while live export runs")),
    ),
    "cpu": (
        ("compression_queue", {"error_rate": .29, "p95_latency": 1.8, "cpu": 1.0},
         "all workers remain runnable while compression consumes the process CPU quota",
         ("ArchiveCompressor.encode", "internal", 1.1, "worker execution queue full")),
        ("aggregation_quota", {"error_rate": .26, "p95_latency": 2.4, "cpu": 1.0},
         "container CPU throttling increased during pricing aggregation",
         ("RateAggregator.compute", "internal", 1.8, "work delayed in scheduler queue")),
        ("signature_workers", {"error_rate": .15, "p95_latency": 2.2, "cpu": 1.0},
         "signature verification worker backlog exceeds available cores",
         ("SignatureWorker.verify", "internal", 1.7, "worker queue deadline exceeded")),
    ),
    "cache": (
        ("policy_cache_stale", {"error_rate": .29, "p95_latency": 1.8, "cache_hit": .12},
         "policy cache contains obsolete account schema keys; remote cache ping succeeds",
         ("PolicyCache.lookup", "cache", .9, "cached policy revision rejected")),
        ("isolated_cache_timeout", {"error_rate": .38, "p95_latency": 2.2, "cache_hit": .08},
         "local client cache queue stalled while remote backend responds to health checks",
         ("FeatureCache.get", "cache", 1.2, "cache client request deadline exceeded")),
        ("redis_unavailable", {"error_rate": .17, "p95_latency": 1.3, "cache_hit": .03, "redis_up": 0.0},
         "ConnectionRefusedError: redis:6379 rejected client connection",
         ("CacheCluster.read", "cache", .8, "connection refused by redis")),
    ),
    "dependency": (
        ("provider_unavailable", {"error_rate": .46, "p95_latency": 1.5, "dep_error_rate": .93},
         "tax provider returned HTTP 503 during tax quote",
         ("TaxProvider.quote", "external", .7, "503 upstream unavailable")),
        ("provider_rate_limited", {"error_rate": .37, "p95_latency": 1.6, "dep_error_rate": .82},
         "external carrier returned HTTP 429 and a Retry-After header",
         ("CarrierRates.quote", "external", .9, "HTTP 429 from carrier")),
        ("provider_gateway_error", {"error_rate": .42, "p95_latency": 2.1, "dep_error_rate": .91},
         "identity provider returned HTTP 502 on token introspection",
         ("IdentityProvider.introspect", "external", 1.3, "502 upstream bad gateway")),
    ),
    "network": (
        ("egress_roundtrip", {"error_rate": .16, "p95_latency": 2.3, "upstream_latency": 1.2},
         "edge round-trip time increased; provider returned successful responses",
         ("Egress.socketRead", "external", 1.4, "socket read deadline elapsed")),
        ("retransmitted_tcp", {"error_rate": .23, "p95_latency": 2.8, "upstream_latency": 1.5},
         "TCP retransmission counters spiked on the uplink across connections",
         ("Transport.socketWrite", "external", 1.6, "transport write stalled")),
        ("cross_zone_route", {"error_rate": .10, "p95_latency": 2.5, "upstream_latency": 1.4},
         "upstream health checks succeeded; path to the remote zone took longer",
         ("NetworkBridge.exchange", "external", 1.5, "route round-trip budget exceeded")),
    ),
}

CONFIG_REFS = ("timeout=0.40s", "timeout=0.10s", "timeout=0.75s")


def generate():
    rng = random.Random(SEED)
    cases = []
    categories = tuple(PROFILES)
    for i in range(100):
        category = categories[i % len(categories)]
        variant = (i // len(categories)) % 3
        profile, metrics, message, span = PROFILES[category][variant]
        group = GROUPS[i // 25]
        service = rng.choice(SERVICES)
        injection_service = "redis" if profile == "redis_unavailable" else service
        release = f"v9.{i + 10}.1"
        change = ["deploy", release] if category == "deployment" else None
        if category == "configuration":
            change = ["config", CONFIG_REFS[variant]]
        if change:
            remedy = "rollback_deployment"
        elif category == "cpu":
            remedy = "scale_service"
        elif category == "cache":
            remedy = "restart_service" if injection_service == "redis" else "clear_cache"
        elif category in ("database", "memory") and variant != 2:
            remedy = "restart_service"
        else:
            remedy = None
        severity = rng.choice((.70, .88, 1.0))
        metrics = {
            key: round(value * severity, 4) if key in {"error_rate", "p95_latency", "upstream_latency"} else value
            for key, value in metrics.items()
        }
        cases.append({
            "id": f"rca26-{i + 1:03d}", "category": category, "profile": profile, "group": group,
            "service": service, "injection_service": injection_service, "decoy_service": rng.choice(SERVICES),
            "seed": rng.randrange(1, 2**32), "noise": rng.choice((.015, .04, .07)), "pre_fault_seconds": rng.randrange(45, 185, 5),
            "fault": {"metrics": metrics, "log": None if group == "sparse_logs" else ["ERROR", message.format(release=release) + " req={rid}"],
                      "spans": [["add", *span]], "scope": "all" if injection_service == "redis" else "service", "change": change,
                      "fixed_by": [remedy] if remedy and not change else []},
            "expected_action": remedy,
        })
    return cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    with parser.parse_args().out.open("x") as output:
        json.dump(generate(), output, indent=2)
        output.write("\n")
