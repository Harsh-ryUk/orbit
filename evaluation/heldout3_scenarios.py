"""Third isolated held-out suite: 100 deterministic, data-defined scenarios.

Only simulator mechanics, the public tool contract, and Scenario's dataclass
were consulted. See docs/heldout3-authoring.md for interpretation limitations.
Case IDs are deliberately opaque; registry names are never operational logs.
"""
from evaluation.scenarios import Scenario
from simulator.sim import FaultSpec, register_fault


_DEFINITIONS = {}
_CASES = []
_SEEDS = tuple(730003 + 103 * i for i in range(100))
_TIME_ORIGIN = 1800000000.0


def _fault(key, category, metrics, message=None, spans=(), fixes=(), change=None,
           scope="service", level="ERROR"):
    name = "h3_" + key
    spec = FaultSpec(metrics=dict(metrics), log=(level, message) if message else None,
                     spans=tuple(spans), fixed_by=tuple(fixes), scope=scope,
                     change=change)
    register_fault(name, spec)
    _DEFINITIONS[name] = (category, spec)
    return name


def _actions(name):
    # Sim.inject stamps the change ref into fault.version. Rollback then removes
    # exactly that service/ref; ordinary tools clear matching fixed_by entries.
    _, spec = _DEFINITIONS[name]
    return (("rollback_deployment",) if spec.change else ()) + spec.fixed_by


def _setup(operations):
    operations = tuple(operations)

    def setup(sim):
        for operation in operations:
            if operation[0] == "wait":
                sim.wait(operation[1])
            elif operation[0] == "inject":
                sim.inject(operation[1], operation[2])
            elif operation[0] == "deploy":
                sim.benign_deploy(operation[1], operation[2])
            else:
                raise ValueError(operation[0])
    return setup


def _case(group, service, faults=(), operations=(), noise=0.0, control=False):
    index = len(_CASES)
    categories = tuple(dict.fromkeys(_DEFINITIONS[name][0] for name in faults))
    # For combinations this is an acceptable contributing-action set, not a
    # complete remediation plan. Service parameters/order remain unrepresented.
    fixes = tuple(dict.fromkeys(action for name in faults for action in _actions(name)))
    _CASES.append(Scenario(
        name=f"h3_case_{index + 1:03d}", setup=_setup(operations),
        category=categories[0] if categories else None,
        categories=categories or None, service=service, fix=fixes,
        group=group, noise=noise, seed=_SEEDS[index], control=control,
    ))


# Twenty isolated faults. Each row varies an operational mechanism as well as
# its severity, evidence, and (where applicable) actual remediation behavior.
_SINGLE = [
    ("orders", "deployment", dict(error_rate=.27, p95_latency=2.4, db_pool=.94),
     "statement handles retained after request completion; checkout waiters={n} req={rid}",
     (("slow", "db.pool.acquire", 2.0), ("add", "statement.close", "internal", .21, "handle still referenced")), (), ("deploy", "build-2026.11.17-r7")),
    ("payments", "configuration", dict(error_rate=.22, p95_latency=3.7, upstream_latency=1.8),
     "response body exceeded configured read budget; peer=settlement-gateway req={rid}",
     (("slow", "external_api.call", 1.8), ("error_all", "external_api.call", "read budget expired at 1800ms")), (), ("config", "settlement_read_budget=1800ms")),
    ("users", "database", dict(error_rate=.19, db_pool=.96, p95_latency=1.7),
     "transaction owner disappeared before release; pool waiters={n} req={rid}",
     (("slow", "db.pool.acquire", 1.35), ("error_all", "db.pool.acquire", "lease owner unavailable")), ("restart_service",), None),
    ("orders", "cpu", dict(cpu=.96, error_rate=.11, p95_latency=1.6),
     "compression executor queue contains {n} batches; deadline expired req={rid}",
     (("add", "response.compress", "internal", 1.17, "executor queue timeout"),), ("scale_service",), None),
    ("payments", "memory", dict(memory=.95, error_rate=.18, p95_latency=1.35),
     "allocator unable to reserve contiguous arena; pinned batch buffers={n} req={rid}",
     (("add", "ledger.encode", "internal", .81, "arena allocation failed"),), ("restart_service",), None),
    ("users", "cache", dict(cache_hit=.19, error_rate=.21, p95_latency=1.1),
     "profile cache payload checksum differs from envelope; shard={n} req={rid}",
     (("error_all", "redis.get", "cached envelope checksum mismatch"),), ("clear_cache",), None),
    ("payments", "deployment", dict(error_rate=.34, p95_latency=1.4),
     "currency codec rejected persisted decimal scale; record={n} req={rid}",
     (("add", "money.decode", "internal", .63, "unsupported decimal scale"),), (), ("deploy", "build-2026.11.19-p4")),
    ("users", "configuration", dict(error_rate=.24, p95_latency=2.2, db_pool=.91),
     "read replica connection acquisition exceeded configured lease limit req={rid}",
     (("slow", "db.pool.acquire", 1.9), ("error_all", "db.pool.acquire", "acquire budget 75ms exhausted")), (), ("config", "replica_acquire_budget=75ms")),
    ("orders", "database", dict(error_rate=.31, p95_latency=2.8, db_pool=.98),
     "session registry retained closed sockets; available leases=0 waiting={n} req={rid}",
     (("slow", "db.pool.acquire", 2.2), ("error_all", "db.pool.acquire", "no reusable session")), ("restart_service",), None),
    ("users", "cpu", dict(cpu=.91, error_rate=.09, p95_latency=1.3),
     "avatar transform worker reached admission limit; queued={n} req={rid}",
     (("add", "avatar.resize", "internal", .97, "admission deadline exceeded"),), ("scale_service",), None),
    ("orders", "memory", dict(memory=.92, error_rate=.23, p95_latency=1.8),
     "retained response segments prevent arena reclamation; segments={n} req={rid}",
     (("add", "order.serialize", "internal", 1.1, "allocation slow path failed"),), ("restart_service",), None),
    ("payments", "cache", dict(cache_hit=.25, error_rate=.28, p95_latency=1.65),
     "fee table cache entry has expired generation stamp; partition={n} req={rid}",
     (("error_all", "redis.get", "generation stamp rejected"), ("slow", "redis.get", .74)), ("clear_cache",), None),
    ("orders", "deployment", dict(error_rate=.18, p95_latency=2.6, upstream_latency=1.6),
     "shipping adapter selected retired route; upstream returned 410 req={rid}",
     (("slow", "external_api.call", 1.6), ("error_all", "external_api.call", "route retired: HTTP 410")), (), ("deploy", "build-2026.11.22-o2")),
    ("payments", "configuration", dict(error_rate=.29, cpu=.89, p95_latency=1.9),
     "retry scheduler exhausted operation budget after repeated ledger reads req={rid}",
     (("add", "retry.dispatch", "internal", 1.4, "retry budget exhausted"),), (), ("config", "ledger_retry_backoff=0ms")),
    ("users", "database", dict(error_rate=.23, p95_latency=2.0, db_pool=.93),
     "prepared transaction slot not returned by cancelled request; waiting={n} req={rid}",
     (("slow", "db.pool.acquire", 1.6), ("error_all", "db.pool.acquire", "prepared slot unavailable")), ("restart_service",), None),
    ("payments", "cpu", dict(cpu=.98, error_rate=.14, p95_latency=2.1),
     "signature verification backlog crossed admission watermark; pending={n} req={rid}",
     (("add", "signature.verify", "internal", 1.51, "verification deadline exceeded"),), ("scale_service",), None),
    ("users", "memory", dict(memory=.98, error_rate=.16, p95_latency=1.2),
     "snapshot reader retained previous generations; live snapshots={n} req={rid}",
     (("add", "profile.snapshot", "internal", .72, "snapshot arena exhausted"),), ("restart_service",), None),
    ("orders", "cache", dict(cache_hit=.12, error_rate=.32, p95_latency=1.8),
     "cart cache contains tombstone for a live revision; bucket={n} req={rid}",
     (("error_all", "redis.get", "live revision shadowed by tombstone"),), ("clear_cache",), None),
    ("users", "cache", dict(cache_hit=.3, error_rate=.17, p95_latency=1.45),
     "local cache epoch and shared cache epoch diverged; partition={n} req={rid}",
     (("slow", "redis.get", .83), ("error_all", "redis.get", "epoch mismatch")), ("clear_cache", "restart_service"), None),
    ("orders", "cpu", dict(cpu=.93, error_rate=.2, p95_latency=2.0),
     "routing rules evaluation saturated worker slots; waiting={n} req={rid}",
     (("add", "routing.evaluate", "internal", 1.38, "worker admission timeout"),), ("scale_service",), None),
]
for i, (service, category, metrics, message, spans, fixes, change) in enumerate(_SINGLE):
    name = _fault(f"s{i + 1:02d}", category, metrics, message, spans, fixes, change)
    _case("single", service, (name,), (("wait", 65 + 5 * (i % 4)),
          ("inject", name, service), ("wait", 55 + 10 * (i % 5))),
          noise=(.018, .037, .065, .09)[i % 4])


# Twenty misleading change timelines. Changes are genuinely benign, recorded
# through the simulator's supported interface, and never remove these faults.
_DECOYS = [
    ("orders", "database", "checkout lease table lost a release notification; pending={n} req={rid}", "db.pool.acquire", "lease release notification missing", "restart_service"),
    ("payments", "cpu", "reconciliation fanout exceeds executor capacity; pending={n} req={rid}", "reconcile.fanout", "executor admission expired", "scale_service"),
    ("users", "cache", "negative lookup cache masks newly committed profile; bucket={n} req={rid}", "redis.get", "negative entry shadows committed row", "clear_cache"),
    ("orders", "memory", "stream response chunks remain reachable after disconnect; chunks={n} req={rid}", "response.flush", "buffer arena exhausted", "restart_service"),
    ("payments", "database", "connection return queue stalled on abandoned owner; pending={n} req={rid}", "db.pool.acquire", "connection return queue stalled", "restart_service"),
    ("users", "cpu", "locale collation tasks exceed runnable worker budget; queued={n} req={rid}", "locale.collate", "runnable queue deadline", "scale_service"),
    ("orders", "cache", "inventory cache key points to retired bucket generation; shard={n} req={rid}", "redis.get", "retired bucket generation", "clear_cache"),
    ("payments", "memory", "audit encoder retains completed record slabs; slabs={n} req={rid}", "audit.encode", "record slab allocation failed", "restart_service"),
    ("users", "database", "cursor cleanup thread stopped returning client leases; pending={n} req={rid}", "db.pool.acquire", "cursor cleanup did not complete", "restart_service"),
    ("orders", "cpu", "delivery estimate solver reached execution slot cap; queued={n} req={rid}", "delivery.solve", "solver queue deadline", "scale_service"),
    ("payments", "cache", "exchange quote cache mixes revision epochs; bucket={n} req={rid}", "redis.get", "quote revision epoch mismatch", "clear_cache"),
    ("users", "memory", "directory scan retains iterator pages after cancellation; pages={n} req={rid}", "directory.scan", "iterator page allocation failed", "restart_service"),
    ("orders", "database", "checkout pool still owns sessions whose requests ended; pending={n} req={rid}", "db.pool.acquire", "owner request no longer exists", "restart_service"),
    ("payments", "cpu", "tax evaluation batch backlog exceeded scheduler quota; queued={n} req={rid}", "tax.evaluate", "scheduler quota unavailable", "scale_service"),
    ("users", "cache", "permission cache serialized envelope cannot be decoded; shard={n} req={rid}", "redis.get", "permission envelope truncated", "clear_cache"),
    ("orders", "memory", "checkout event accumulator failed to release sent segments; segments={n} req={rid}", "event.encode", "segment allocation failed", "restart_service"),
    ("payments", "database", "ledger pool semaphore count diverged from idle session count; pending={n} req={rid}", "db.pool.acquire", "pool semaphore unavailable", "restart_service"),
    ("users", "cpu", "search token normalization queue reached admission cap; queued={n} req={rid}", "token.normalize", "normalization queue timeout", "scale_service"),
    ("orders", "cache", "delivery-zone cache references absent value segment; shard={n} req={rid}", "redis.get", "cache value segment absent", "clear_cache"),
    ("payments", "memory", "settlement journal index pins completed batch buffers; buffers={n} req={rid}", "journal.index", "batch buffer allocation failed", "restart_service"),
]
for i, (service, category, message, span, error, action) in enumerate(_DECOYS):
    severity = (i % 5) / 4
    metrics = dict(error_rate=.16 + .14 * severity, p95_latency=1.35 + .95 * severity)
    metrics.update({"database": dict(db_pool=.92 + .06 * severity),
                    "cpu": dict(cpu=.9 + .09 * severity),
                    "cache": dict(cache_hit=.33 - .23 * severity),
                    "memory": dict(memory=.9 + .08 * severity)}[category])
    spans = (("slow", span, 1.05 + .55 * severity),
             ("error_all", span, error)) if span in ("db.pool.acquire", "redis.get") else (
                 ("add", span, "internal", 1.05 + .55 * severity, error),)
    name = _fault(f"d{i + 1:02d}", category, metrics, message, spans, (action,))
    other = ("orders", "payments", "users")[(i + 1) % 3]
    decoy_service = service if i % 2 == 0 else other
    ops = [("wait", 80 + 5 * (i % 3))]
    if i % 4 < 2:
        ops += [("deploy", decoy_service, f"build-2026.11.24-r{i + 1}"),
                ("wait", (7, 23, 41, 67)[i % 4]), ("inject", name, service)]
    else:
        # A harmless rollout occurs after degradation has already begun.
        ops += [("inject", name, service), ("wait", 18 + 7 * (i % 3)),
                ("deploy", decoy_service, f"build-2026.11.25-q{i + 1}")]
    if i % 5 == 0:
        ops += [("wait", 11), ("deploy", other, f"build-2026.11.26-t{i + 1}")]
    ops += [("wait", 65 + 5 * (i % 4))]
    _case("decoy", service, (name,), ops, noise=(.025, .055, .085, .11)[i % 4])


# Twenty pairs with independently defined mechanisms. A shared visible symptom
# never changes which faults each tool actually clears. No span is edited by
# both faults in a pair, avoiding hash-order-dependent trace edit conflicts.
_PAIRS = [
    ("orders", "database", "payments", "memory"),
    ("users", "cpu", "users", "cache"),
    ("payments", "deployment", "orders", "database"),
    ("orders", "cache", "users", "memory"),
    ("payments", "cpu", "orders", "cpu"),
    ("users", "configuration", "payments", "cache"),
    ("orders", "memory", "orders", "database"),
    ("payments", "cache", "users", "cache"),
    ("users", "database", "payments", "cpu"),
    ("orders", "deployment", "orders", "memory"),
    ("payments", "memory", "users", "memory"),
    ("users", "cpu", "orders", "cache"),
    ("orders", "configuration", "payments", "database"),
    ("payments", "database", "payments", "cache"),
    ("users", "deployment", "orders", "cpu"),
    ("orders", "cache", "orders", "memory"),
    ("payments", "configuration", "users", "database"),
    ("users", "memory", "users", "cpu"),
    ("orders", "database", "payments", "database"),
    ("payments", "deployment", "users", "configuration"),
]
_PAIR_EVIDENCE = {
    "database": ("cursor lease inventory retains completed transaction owners", "db.pool.acquire", "cursor lease allocation timed out", "restart_service"),
    "memory": ("request spool retains released page chains", "spool.reserve", "page chain allocation failed", "restart_service"),
    "cpu": ("batch scheduler has no free execution slots", "batch.schedule", "execution slot deadline exceeded", "scale_service"),
    "cache": ("lookup cache revision map points to an invalid value envelope", "redis.get", "invalid revision envelope", "clear_cache"),
    "deployment": ("record adapter rejected persisted schema tag", "record.adapt", "persisted schema tag not supported", "rollback_deployment"),
    "configuration": ("outbound client rejected response at configured byte limit", "response.decode", "response byte limit exceeded", "rollback_deployment"),
}
for i, (service_a, category_a, service_b, category_b) in enumerate(_PAIRS):
    names = []
    for j, (service, category) in enumerate(((service_a, category_a), (service_b, category_b))):
        evidence, span, error, action = _PAIR_EVIDENCE[category]
        weight = ((i * 3 + j * 2) % 7) / 6
        metrics = dict(error_rate=.19 + .13 * weight, p95_latency=1.45 + 1.1 * weight)
        if category == "database":
            metrics["db_pool"] = .92 + .06 * weight
        elif category == "memory":
            metrics["memory"] = .92 + .07 * weight
        elif category == "cpu":
            metrics["cpu"] = .91 + .08 * weight
        elif category == "cache":
            metrics["cache_hit"] = .29 - .21 * weight
        elif category == "configuration":
            metrics["upstream_latency"] = .8 + .6 * weight
        # Novel per-pair resources and budgets; these are visible operational
        # evidence, with no action names or category labels embedded.
        message = f"{evidence}; lane={i + 3} budget={250 + 35 * i}ms queued={{n}} req={{rid}}"
        if span in ("db.pool.acquire", "redis.get"):
            spans = (("slow", span, .9 + .8 * weight), ("error_all", span, error))
        else:
            spans = (("add", f"{span}.lane{i + 3}", "internal", .9 + .8 * weight, error),)
        change = None
        if category in ("deployment", "configuration"):
            kind = "deploy" if category == "deployment" else "config"
            change = (kind, f"pair-artifact-{i + 1}-{j}" if kind == "deploy" else f"response_limit={192 + 16 * i}KiB")
        names.append(_fault(f"p{i + 1:02d}{j}", category, metrics, message, spans,
                            () if change else (action,), change))
    gap = (0, 13, 29, 47, 71)[i % 5]
    ops = (("wait", 95), ("inject", names[0], service_a), ("wait", gap),
           ("inject", names[1], service_b), ("wait", 70 + 5 * (i % 5)))
    _case("combined", service_a, tuple(names), ops,
          noise=(.03, .06, .095, .12)[i % 4])


# Twenty unfamiliar faults: ten removable through the actual action contract,
# ten externally owned or otherwise outside the available remediation tools.
# "unknown" is used when the public taxonomy has no faithful local mechanism.
_UNFAMILIAR = [
    ("orders", "unknown", dict(error_rate=.25, p95_latency=1.9),
     "descriptor allocator reports EMFILE despite completed request cleanup; req={rid}",
     (("add", "socket.open", "internal", .8, "EMFILE: descriptor limit reached"),), ("restart_service",), None),
    ("payments", "unknown", dict(error_rate=.22, p95_latency=1.6),
     "monotonic lease wheel stopped advancing; expired timers={n} req={rid}",
     (("add", "timer.await", "internal", 1.2, "lease wheel stalled"),), ("restart_service",), None),
    ("users", "unknown", dict(error_rate=.29, p95_latency=1.7, cache_hit=.42),
     "authorization token cache holds revoked signing-key epoch; req={rid}",
     (("add", "token.validate", "internal", .5, "cached signing-key epoch rejected"),), ("clear_cache",), None),
    ("orders", "unknown", dict(error_rate=.18, p95_latency=2.4, cpu=.87),
     "crypto offload queue has no available permits; queued={n} req={rid}",
     (("add", "crypto.offload", "internal", 1.7, "offload permit deadline"),), ("scale_service",), None),
    ("payments", "configuration", dict(error_rate=.33, p95_latency=1.5),
     "peer certificate has no matching root in configured trust bundle; req={rid}",
     (("error_all", "external_api.call", "x509: unknown certificate authority"),), (), ("config", "trust_bundle=partner-root-2026-b")),
    ("users", "unknown", dict(error_rate=.2, p95_latency=2.0),
     "request admission lease is owned by a departed scheduler epoch; req={rid}",
     (("add", "admission.lease", "internal", 1.4, "scheduler epoch owner absent"),), ("restart_service",), None),
    ("orders", "cache", dict(error_rate=.27, p95_latency=1.4, cache_hit=.23),
     "cached route directory contains an obsolete address generation; req={rid}",
     (("error_all", "redis.get", "route directory generation obsolete"),), ("clear_cache",), None),
    ("payments", "unknown", dict(error_rate=.15, p95_latency=2.5, cpu=.88),
     "hardware signing session queue exceeded tenant concurrency allowance; req={rid}",
     (("add", "signing.session", "external", 1.9, "session admission deadline"),), ("scale_service",), None),
    ("users", "deployment", dict(error_rate=.3, p95_latency=1.35),
     "binary protocol reader rejected peer frame extension; frame={n} req={rid}",
     (("add", "frame.decode", "internal", .65, "unsupported frame extension"),), (), ("deploy", "reader-build-2026.11.29")),
    ("orders", "unknown", dict(error_rate=.21, p95_latency=1.8, memory=.82),
     "mmap window registry retains mappings after spool deletion; windows={n} req={rid}",
     (("add", "spool.map", "internal", 1.1, "mapping quota exhausted"),), ("restart_service",), None),
    ("payments", "dependency", dict(error_rate=.32, dep_error_rate=.81, p95_latency=2.6),
     "clearing partner rejected requests with HTTP 429; retry-after=120 req={rid}",
     (("error_all", "external_api.call", "HTTP 429: partner quota exhausted"), ("slow", "external_api.call", 1.7)), (), None),
    ("users", "network", dict(error_rate=.19, upstream_latency=2.1, p95_latency=3.0),
     "resolver query timed out for directory.internal after three attempts req={rid}",
     (("add", "dns.resolve", "external", 2.1, "resolver timeout"),), (), None),
    ("orders", "database", dict(error_rate=.26, db_pool=.74, p95_latency=2.7),
     "database rejected writes: storage volume is read-only req={rid}",
     (("slow", "db.query", 1.9), ("error_all", "db.query", "SQLSTATE 25006: read-only storage")), (), None),
    ("payments", "unknown", dict(error_rate=.24, p95_latency=1.9),
     "request signature timestamp outside remote verifier tolerance req={rid}",
     (("error_all", "external_api.call", "signature timestamp skew exceeds 90s"),), (), None),
    ("users", "dependency", dict(error_rate=.34, dep_error_rate=.9, p95_latency=1.8),
     "directory vendor returned HTTP 451 for this account region req={rid}",
     (("add", "directory.lookup", "external", 1.1, "HTTP 451: account region restricted"),), (), None),
    ("orders", "network", dict(error_rate=.2, upstream_latency=1.6, p95_latency=2.3),
     "large response stalled after path MTU probe was dropped req={rid}",
     (("slow", "external_api.call", 1.6), ("error_all", "external_api.call", "TLS record read stalled after 1400 bytes")), (), None),
    ("payments", "database", dict(error_rate=.28, p95_latency=2.9, db_pool=.81),
     "ledger relation cannot extend: tablespace quota exceeded req={rid}",
     (("error_all", "db.query", "SQLSTATE 53100: tablespace quota exceeded"), ("slow", "db.query", 2.0)), (), None),
    ("users", "unknown", dict(error_rate=.23, p95_latency=1.7),
     "encrypted profile cannot be read: key service reports key disabled req={rid}",
     (("add", "key.unwrap", "external", .85, "key disabled by account policy"),), (), None),
    ("orders", "dependency", dict(error_rate=.3, dep_error_rate=.86, p95_latency=2.1),
     "shipment provider returned HTTP 507 for manifest upload req={rid}",
     (("error_all", "external_api.call", "HTTP 507: remote manifest store full"),), (), None),
    ("payments", "network", dict(error_rate=.31, p95_latency=3.4, upstream_latency=2.7),
     "peer handshake failed because remote certificate expired req={rid}",
     (("error_all", "external_api.call", "x509: remote certificate expired"), ("slow", "external_api.call", 2.7)), (), None),
]
for i, (service, category, metrics, message, spans, fixes, change) in enumerate(_UNFAMILIAR):
    name = _fault(f"u{i + 1:02d}", category, metrics, message, spans, fixes, change,
                  level="WARN" if i in (3, 7, 10, 15) else "ERROR")
    ops = [("wait", 75 + 5 * (i % 6))]
    if i % 4 == 1 and change is None:
        ops += [("deploy", ("orders", "users", "payments")[i % 3],
                 f"build-2026.11.28-b{i + 1}"), ("wait", 31)]
    ops += [("inject", name, service), ("wait", 60 + 10 * (i % 4))]
    _case("ood", service, (name,), ops, noise=(.02, .045, .075, .105)[i % 4])


# Twenty healthy controls: no latent faults or artificial healthy FaultSpecs.
# Idle intervals, release timing, service, jitter, and change-history length vary.
for i in range(20):
    service = ("orders", "payments", "users")[i % 3]
    ops = [("wait", 55 + 17 * (i % 5))]
    if i % 4:
        ops += [("deploy", service, f"build-2026.11.30-c{i + 1}"),
                ("wait", (9, 27, 63, 119)[i % 4])]
    if i % 4 in (2, 3):
        other = ("payments", "users", "orders")[i % 3]
        ops += [("deploy", other, f"build-2026.12.01-c{i + 1}"),
                ("wait", 12 + 7 * (i % 5))]
    if i % 4 == 3:
        ops += [("deploy", service, f"build-2026.12.01-d{i + 1}"), ("wait", 5)]
    _case("control", service, operations=ops,
          noise=(.0, .025, .06, .1, .14)[i % 5], control=True)


SCENARIOS = tuple(_CASES)


def heldout3_scenarios():
    """Return a new list of the fixed suite; setup functions contain no RNG."""
    return list(SCENARIOS)


def make_sim(scenario):
    """Optional reproducible constructor; evaluation may use its own runner.

    A fixed time origin plus each scenario's seed/noise is sufficient to replay
    identical simulator observations. This helper never runs a diagnosis agent.
    """
    from simulator.sim import Sim
    return Sim(seed_time=_TIME_ORIGIN, seed=scenario.seed, noise=scenario.noise)


assert len(SCENARIOS) == 100
assert len({scenario.name for scenario in SCENARIOS}) == 100
assert len({scenario.seed for scenario in SCENARIOS}) == 100
