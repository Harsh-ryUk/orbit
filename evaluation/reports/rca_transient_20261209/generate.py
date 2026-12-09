"""Build the frozen follow-up corpus from synthetic mechanism profiles."""

import argparse
import json
from pathlib import Path
import random


SEED = 2026120901
SERVICES = ("orders", "payments", "users")

# Each profile supplies SLO severity, a resource signal, a local log, and a span.
PROFILES = {
    "deployment": (
        ("decoder_shape", .42, 1.9, {}, "PdfMetadata.parse stopped accepting legacy flags in version {release}",
         "PdfMetadata.parse", "internal", "legacy flag missing from release schema"),
        ("route_retries", .35, 2.4, {"dep_error_rate": .30}, "version {release} introduced a retry loop in CarrierRouter.forward",
         "CarrierRouter.forward", "internal", "retry budget exhausted before forwarding"),
        ("conditional_locking", .28, 2.1, {"db_pool": .98}, "ShippingMatrix.lookup started holding a database lease on version {release}",
         "ShippingMatrix.lookup", "internal", "lock held while computing shipping options"),
    ),
    "configuration": (
        ("response_cutoff", .31, 1.9, {}, "read abandoned after configured timeout=0.6s elapsed",
         "StatementClient.receive", "external", "caller timeout=0.6s expired"),
        ("connector_cutoff", .39, 2.2, {"dep_error_rate": .21}, "connector deadlines use the active timeout=0.3s setting",
         "ZoneConnector.open", "external", "active timeout=0.3s reached"),
        ("lease_cutoff", .30, 1.75, {"db_pool": .96}, "configured timeout=0.15s exceeded while waiting for a lease",
         "AsyncPool.borrow", "db", "checkout waiter exceeded timeout=0.15s"),
    ),
    "database": (
        ("orphaned_cursor_leases", .40, 2.15, {"db_pool": .99}, "pool report: 12 orphaned connections from completed requests",
         "SqlSessionPool.getConnection", "db", "waited for available pool lease"),
        ("forgotten_cancelled_leases", .34, 2.45, {"db_pool": .99}, "local request context finished but the connection remains checked out",
         "pgxpool.Acquire", "db", "context deadline exceeded during pool checkout"),
        ("remote_row_contention", .42, 2.6, {"db_pool": .96}, "SQLSTATE 55P03 lock wait on the remote database primary",
         "InvoiceRow.update", "db", "lock not available on primary"),
    ),
    "memory": (
        ("retained_preview_assets", .32, 1.85, {"memory": .99}, "heap report: local preview registry holds completed request buffers",
         "PreviewRegistry.evict", "internal", "heap allocation failed while staging preview"),
        ("retained_diff_arrays", .25, 2.02, {"memory": .98}, "process-local diff cache retains arrays after its owner jobs completed",
         "DiffCache.flush", "internal", "memory limit reached while allocating diff pages"),
        ("live_zip_footprint", .33, 2.2, {"memory": .99}, "active zip work owns the memory; each export is still running",
         "ZipWorker.flush", "internal", "working set reached the memory ceiling"),
    ),
    "cpu": (
        ("thumbnail_burst", .27, 1.85, {"cpu": 1.0}, "thumbnail workers used their CPU quota and reached the queue deadline",
         "ThumbnailRenderer.resample", "internal", "work starved waiting for available cores"),
        ("catalog_computation", .31, 2.35, {"cpu": 1.0}, "catalog compute lanes saturated under the container CPU quota",
         "CatalogPricing.expand", "internal", "worker scheduler delay"),
        ("crypto_backlog", .18, 2.15, {"cpu": .99}, "link verification workers hit an execution deadline on all cores",
         "LinkVerifier.verify", "internal", "worker execution deadline elapsed"),
    ),
    "cache": (
        ("obsolete_price_entries", .28, 1.85, {"cache_hit": .11}, "local prices cache holds obsolete rounding entries",
         "PriceCache.get", "cache", "cached rounding metadata rejected"),
        ("redis_disconnect", .20, 1.45, {"cache_hit": .02, "redis_up": 0.0}, "ConnectionRefusedError: redis:6379 refused connection",
         "PriceBuckets.read", "cache", "connection refused by Redis"),
        ("obsolete_rate_windows", .36, 2.1, {"cache_hit": .07}, "rate cache contains expired route windows while backend remains healthy",
         "RouteWindowCache.get", "cache", "stale route window returned"),
    ),
    "dependency": (
        ("provider_read_only", .40, 1.55, {"dep_error_rate": .9}, "external shipment provider returned HTTP 503",
         "ShipmentProvider.book", "external", "503 shipment providers unavailable"),
        ("provider_quota", .32, 1.75, {"dep_error_rate": .85}, "external tariff service returned HTTP 429",
         "TariffProvider.get", "external", "429 tariff service rate limit"),
        ("provider_gateway_fault", .42, 2.2, {"dep_error_rate": .94}, "external oracle returned HTTP 502 for price lookup",
         "ExchangeOracle.current", "external", "502 upstream gateway"),
    ),
    "network": (
        ("transit_packet_loss", .18, 2.2, {"upstream_latency": 1.25}, "peer still responds while edge links report higher retransmits",
         "EdgeLink.read", "external", "response deadline after packet loss"),
        ("dns_path_delay", .21, 2.5, {"upstream_latency": 1.45}, "resolvers eventually return valid results after a slow network round trip",
         "DnsTransport.resolution", "external", "resolver path took too long"),
        ("inter_region_delay", .13, 2.15, {"upstream_latency": 1.24}, "cross-region latency increased with the provider API still up",
         "InterRegionClient.exchange", "external", "socket deadline elapsed"),
    ),
}

DISTRACTORS = (
    {"error_rate": .25, "p95_latency": 1.25},
    {"error_rate": .33, "p95_latency": .95},
    {"error_rate": .10, "p95_latency": 1.7},
    {"error_rate": .23, "p95_latency": 1.4, "cpu": .81},
)
GROUPS = ("transient_distractor",) * 4 + ("single_fault",) * 2 + ("benign_release",) * 2 + ("sparse_logs",) * 2


def generate():
    rng = random.Random(SEED)
    groups = list(GROUPS * 10)
    rng.shuffle(groups)
    cases = []
    for i, group in enumerate(groups):
        category = tuple(PROFILES)[i % len(PROFILES)]
        variant = (i // len(PROFILES)) % 3
        name, errors, latency, signals, log, op, kind, diagnostic = PROFILES[category][variant]
        service = rng.choice(SERVICES)
        release = f"v12.{i + 1}.6"
        change = ["deploy", release] if category == "deployment" else None
        if category == "configuration":
            change = ["config", ("timeout=0.6s", "timeout=0.3s", "timeout=0.15s")[variant]]
        injection_service = "redis" if "redis_up" in signals else service
        offered = {"cpu": "scale_service", "memory": "restart_service", "database": "restart_service",
                   "cache": "restart_service" if injection_service == "redis" else "clear_cache"}
        action = "rollback_deployment" if change else offered.get(category)
        if variant == 2 and category in {"memory", "database"}:
            action = None
        severity = rng.choice((.76, .89, 1.0))
        case = dict(id=f"tr26-{i+1:03d}", category=category, profile=name, group=group, service=service,
                    injection_service=injection_service, decoy_service=rng.choice(SERVICES),
                    seed=rng.randrange(1, 2**32), noise=rng.choice((.02, .045, .068)), pre_fault_seconds=rng.randrange(45, 190, 5),
                    expected_action=action, fault=dict(metrics=dict(signals, error_rate=round(errors*severity, 4), p95_latency=round(latency*severity, 4)),
                    log=None if group == "sparse_logs" else ["ERROR", log.format(release=release) + " req={rid}"],
                    spans=[["add", op, kind, round(.6 * latency, 3), diagnostic]], fixed_by=[action] if action and not change else [],
                    scope="all" if injection_service == "redis" else "service", change=change))
        if group == "transient_distractor":
            others = [s for s in SERVICES if s != service]
            alternate = service if rng.random() < .25 else rng.choice(others)
            case["distractor"] = dict(service=alternate, offset=rng.choice((-15, -5, 0, 10)),
                                      duration=rng.choice((12, 18, 24, 32)), metrics=rng.choice(DISTRACTORS))
        cases.append(case)
    return cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    with parser.parse_args().out.open("x") as output:
        json.dump(generate(), output, indent=2)
        output.write("\n")
