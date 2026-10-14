"""Held-out evaluation set, written independently of the system's internals.

Ground truth comes from the physical meaning of each fault in simulator/sim.py (FaultSpec.fixed_by, the _do_*
remediation primitives) and the remediation menu in orbit/tools.py, never from what any diagnoser would do.

Groups: single (one fault), decoy (harmless change precedes a real fault), combined (two real faults),
ood (new fault types the menu covers badly), control (no fault; must not page).

Known simulator quirks that shape the set (see the author's report):
  * inject() records a deploy/config change event at injection time, not at fault onset.
  * redis_down / dependency_down hit several services at once, so `service` for those is the injected one.
  * a remediation that matches a pending (delayed) fault removes it before it starts.
"""
from simulator.sim import FaultSpec, register_fault

from .scenarios import Scenario

# ---------------------------------------------------------------------------------------------------------------
# New fault types (data only). {n} varies per line, {rid} is a request id. Avoid "%s" in templates.
# ---------------------------------------------------------------------------------------------------------------
_NEW = {
    # --- out-of-distribution ---
    "disk_full_wal": FaultSpec(
        metrics=dict(error_rate=0.22, p95_latency=1.4),
        log=("ERROR", "OSError: [Errno 28] No space left on device: '/data/wal/{n}.seg' req={rid}"),
        spans=(("add", "disk.write", "io", 1.1, "OSError: [Errno 28] No space left on device"),),
        fixed_by=()),
    "disk_full_cache_spill": FaultSpec(
        metrics=dict(error_rate=0.18, p95_latency=1.2),
        log=("ERROR", "OSError: [Errno 28] No space left on device: '/var/cache/spill/shard-{n}' req={rid}"),
        spans=(("add", "cache.spill_write", "cache", 0.8, "OSError: [Errno 28] No space left on device"),),
        fixed_by=("clear_cache",)),
    "threadpool_starvation": FaultSpec(
        metrics=dict(p95_latency=3.0, error_rate=0.12),
        log=("ERROR", "RejectedExecutionException: worker pool saturated (active=64/64, queued={n}) req={rid}"),
        spans=(("add", "threadpool.queue_wait", "internal", 2.4, "RejectedExecutionException: pool saturated"),),
        fixed_by=("restart_service", "scale_service")),
    "dns_failure": FaultSpec(
        metrics=dict(error_rate=0.30, p95_latency=2.5, upstream_latency=0.9),
        log=("ERROR", "UnknownHostException: could not resolve host 'db-primary.internal' (EAI_AGAIN) req={rid}"),
        spans=(("add", "dns.resolve", "network", 2.0, "EAI_AGAIN: temporary failure in name resolution"),),
        fixed_by=(), scope="all"),
    "tls_cert_expiry": FaultSpec(
        metrics=dict(error_rate=0.30, dep_error_rate=0.95, p95_latency=0.7),
        log=("ERROR", "SSLError: certificate verify failed: certificate has expired (host=gateway.partner-bank.example) req={rid}"),
        spans=(("error", "external_api.call", "SSLCertVerificationError: certificate has expired"),),
        fixed_by=()),
    "pinned_ca_config": FaultSpec(
        metrics=dict(error_rate=0.26, dep_error_rate=0.9, p95_latency=0.8),
        log=("ERROR", "SSLError: unable to get local issuer certificate (ca_bundle=2019-legacy) req={rid}"),
        spans=(("error", "external_api.call", "SSLCertVerificationError: unable to get local issuer certificate"),),
        change=("config", "ca_bundle=2019-legacy")),
    "queue_backlog": FaultSpec(
        metrics=dict(p95_latency=1.8, memory=0.78, error_rate=0.06),
        log=("WARN", "consumer lag {n}k messages behind on queue orders.events (consumers=2)"),
        spans=(("add", "queue.enqueue", "queue", 1.4),),
        fixed_by=("scale_service",)),
    "slow_disk": FaultSpec(
        metrics=dict(p95_latency=1.6, error_rate=0.04, db_pool=0.78),
        log=("WARN", "fsync took {n}00ms on volume /data (slow disk, threshold 100ms) req={rid}"),
        spans=(("slow", "db.query", 1.3),),
        fixed_by=()),
    "noisy_neighbour": FaultSpec(
        metrics=dict(cpu=0.8, p95_latency=1.1, error_rate=0.05),
        log=("WARN", "cpu steal time {n} pct, container throttled by co-located workload req={rid}"),
        spans=(("slow", "db.query", 0.6),),
        fixed_by=("restart_service", "scale_service")),
    "clock_skew": FaultSpec(
        metrics=dict(error_rate=0.18, p95_latency=0.6),
        log=("ERROR", "TokenValidationError: JWT not yet valid, issued-at is {n}s in the future (clock skew) req={rid}"),
        spans=(("add", "auth.verify_token", "internal", 0.02, "JWT not yet valid: clock skew"),),
        fixed_by=()),
    "fd_exhaustion": FaultSpec(
        metrics=dict(error_rate=0.20, p95_latency=1.3, cpu=0.5),
        log=("ERROR", "OSError: [Errno 24] Too many open files: socket req={rid}"),
        spans=(("error", "db.pool.acquire", "OSError: [Errno 24] Too many open files"),),
        fixed_by=("restart_service",)),
    "stale_cache_schema": FaultSpec(
        metrics=dict(error_rate=0.14, p95_latency=0.55),
        log=("ERROR", "SchemaMismatch: cached payload v1 incompatible with v2 reader (key=entity:{n}) req={rid}"),
        spans=(("error", "redis.get", "SchemaMismatch: cached payload v1 incompatible with reader"),),
        fixed_by=("clear_cache",)),
    "partner_rate_limit": FaultSpec(
        metrics=dict(error_rate=0.12, dep_error_rate=0.5, p95_latency=0.9),
        log=("ERROR", "HTTP 429 Too Many Requests from gateway.partner-bank.example (retry-after={n}s) req={rid}"),
        spans=(("error", "external_api.call", "429 Too Many Requests"), ("slow", "external_api.call", 0.7)),
        fixed_by=()),
    "db_lock_contention": FaultSpec(
        metrics=dict(db_pool=0.92, p95_latency=2.0, error_rate=0.10),
        log=("ERROR", "LockWaitTimeout: lock wait timeout exceeded on table order_items (holder=batch-reindex) req={rid}"),
        spans=(("slow", "db.query", 1.7), ("error", "db.query", "LockWaitTimeout: lock wait timeout exceeded")),
        fixed_by=()),
    # --- mild variants of known classes (symptoms sit close to detection thresholds) ---
    "mild_cpu_creep": FaultSpec(
        metrics=dict(cpu=0.88, p95_latency=0.8, error_rate=0.05),
        log=("WARN", "run queue length {n} above target on worker pool req={rid}"),
        fixed_by=("scale_service",)),
    "mild_heap_growth": FaultSpec(
        metrics=dict(memory=0.88, p95_latency=0.75, error_rate=0.05),
        log=("WARN", "GC pause {n}0ms, old generation near capacity"),
        fixed_by=("restart_service",)),
    "mild_pool_pressure": FaultSpec(
        metrics=dict(db_pool=0.88, p95_latency=0.75, error_rate=0.05),
        log=("WARN", "connection pool near capacity (in_use=18/20, waiting={n}) req={rid}"),
        fixed_by=("restart_service",)),
    "mild_timeout_config": FaultSpec(
        metrics=dict(error_rate=0.07, p95_latency=1.1),
        log=("ERROR", "ReadTimeout: upstream call exceeded timeout=3s req={rid}"),
        spans=(("error", "external_api.call", "ReadTimeout after 3s (timeout=3s)"),),
        change=("config", "timeout=3s")),
    "mild_deploy_regression": FaultSpec(
        metrics=dict(error_rate=0.08, p95_latency=0.9, db_pool=0.82),
        log=("ERROR", "NullPointerException: unhandled error in request handler (build v2.8.2) req={rid}"),
        spans=(("error", "db.query", "unhandled error in handler"),),
        change=("deploy", "v2.8.2")),
    # --- harmless config changes: inject with duration=1 so they only leave a change event behind ---
    "benign_config_a": FaultSpec(metrics={}, change=("config", "pool_size=30")),
}
for _name, _spec in _NEW.items():
    register_fault(_name, _spec)

# ---------------------------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------------------------
_seeds = iter(range(1013, 100000, 29))
CAT = dict(bad_deploy="deployment", db_exhaustion="database", config_regression="configuration", cpu_saturation="cpu",
           memory_leak="memory", redis_down="cache", dependency_down="dependency", network_latency="network",
           mild_cpu_creep="cpu", mild_heap_growth="memory", mild_pool_pressure="database",
           mild_timeout_config="configuration", mild_deploy_regression="deployment")
FIX = dict(bad_deploy=("rollback_deployment",), db_exhaustion=("restart_service",),
           config_regression=("rollback_deployment",), cpu_saturation=("scale_service",),
           memory_leak=("restart_service",), redis_down=("restart_service",), dependency_down=(), network_latency=(),
           mild_cpu_creep=("scale_service",), mild_heap_growth=("restart_service",),
           mild_pool_pressure=("restart_service",), mild_timeout_config=("rollback_deployment",),
           mild_deploy_regression=("rollback_deployment",))


def _sc(name, group, svc, cat, fix, setup, noise, categories=None, control=False):
    return Scenario(name=name, setup=setup, category=cat, service=svc, fix=tuple(fix), categories=categories,
                    group=group, noise=noise, seed=next(_seeds), control=control)


def _fault(fault, svc, delay=0.0):
    return lambda s: s.inject(fault, svc, delay=delay)


def _benign(sim, kind, svc):
    if kind == "deploy":
        sim.benign_deploy(svc)
    else:
        sim.inject("benign_config_a", svc, duration=1)


def _decoy(events, fault, svc, delay=0.0):
    """events: [(seconds_before_fault, 'deploy'|'cfg', service)]; the fault is injected after the last wait."""
    ev = sorted(events, reverse=True)

    def setup(sim):
        prev = ev[0][0]
        for before, kind, esvc in ev:
            sim.wait(prev - before)
            prev = before
            _benign(sim, kind, esvc)
        sim.wait(prev)
        sim.inject(fault, svc, delay=delay)
    return setup


def _loc(fault, svc):  # service a scenario is labelled with (redis is injected on the redis component)
    return "orders" if svc == "redis" else svc


SCENARIOS = []

# ---------------------------------------------------------------------------------------------------------------
# single: one fault each
# ---------------------------------------------------------------------------------------------------------------
_SINGLE = [  # (fault, injected service, onset delay, noise)
    ("bad_deploy", "orders", 45, .06), ("db_exhaustion", "orders", 120, .10), ("config_regression", "orders", 0, .04),
    ("cpu_saturation", "orders", 200, .08), ("memory_leak", "orders", 90, .12), ("dependency_down", "orders", 30, .07),
    ("network_latency", "orders", 150, .05),
    ("bad_deploy", "payments", 300, .09), ("db_exhaustion", "payments", 0, .05), ("config_regression", "payments", 180, .11),
    ("cpu_saturation", "payments", 60, .06), ("memory_leak", "payments", 240, .04), ("dependency_down", "payments", 0, .10),
    ("network_latency", "payments", 100, .12),
    ("bad_deploy", "users", 15, .07), ("db_exhaustion", "users", 270, .12), ("config_regression", "users", 75, .05),
    ("cpu_saturation", "users", 0, .09), ("memory_leak", "users", 135, .06), ("network_latency", "users", 210, .08),
    ("redis_down", "redis", 0, .06),
    # mild: symptoms near thresholds, high noise
    ("mild_cpu_creep", "users", 0, .12), ("mild_heap_growth", "payments", 120, .10), ("mild_pool_pressure", "orders", 60, .08),
    ("mild_timeout_config", "payments", 200, .12), ("mild_deploy_regression", "users", 30, .11),
]
for _f, _s, _d, _n in _SINGLE:
    SCENARIOS.append(_sc(f"h_single_{_f}_{_s}", "single", _loc(_f, _s), CAT[_f], FIX[_f], _fault(_f, _s, _d), _n))
SCENARIOS.append(_sc("h_single_redis_down_late", "single", "orders", "cache", FIX["redis_down"], _fault("redis_down", "redis", 160), .11))

# ---------------------------------------------------------------------------------------------------------------
# decoy: a harmless change precedes a real fault
# ---------------------------------------------------------------------------------------------------------------
_DECOY = [  # (name, events, fault, injected service, onset delay, noise)
    ("cfg_600s_before_bad_deploy", [(600, "cfg", "payments")], "bad_deploy", "payments", 0, .06),
    ("deploy_30s_before_db_exhaustion", [(30, "deploy", "users")], "db_exhaustion", "users", 0, .08),
    ("other_svc_deploy_900s_before_memory_leak", [(900, "deploy", "orders")], "memory_leak", "payments", 0, .05),
    ("cfg_300s_before_cpu", [(300, "cfg", "orders")], "cpu_saturation", "orders", 0, .10),
    ("deploy_120s_before_config_regression", [(120, "deploy", "users")], "config_regression", "users", 0, .07),
    ("other_svc_deploy_60s_before_redis_down", [(60, "deploy", "payments")], "redis_down", "redis", 0, .09),
    ("other_svc_deploy_450s_before_dependency_down", [(450, "deploy", "users")], "dependency_down", "payments", 0, .06),
    ("other_svc_cfg_200s_before_network_latency", [(200, "cfg", "payments")], "network_latency", "orders", 0, .11),
    ("two_decoys_before_bad_deploy_users", [(900, "deploy", "orders"), (400, "cfg", "users")], "bad_deploy", "users", 0, .08),
    ("two_decoys_before_db_exhaustion_payments", [(700, "deploy", "payments"), (100, "cfg", "payments")], "db_exhaustion", "payments", 0, .12),
    ("deploy_45s_before_cpu_users", [(45, "deploy", "users")], "cpu_saturation", "users", 0, .05),
    ("two_decoys_before_memory_leak_orders", [(500, "cfg", "orders"), (30, "deploy", "orders")], "memory_leak", "orders", 0, .09),
    ("cfg_90s_before_bad_deploy_orders", [(90, "cfg", "orders")], "bad_deploy", "orders", 0, .04),
    ("deploy_240s_before_config_regression_payments", [(240, "deploy", "payments")], "config_regression", "payments", 0, .10),
    ("two_decoys_before_network_latency_payments", [(60, "deploy", "payments"), (300, "deploy", "users")], "network_latency", "payments", 0, .07),
    ("mixed_decoys_before_delayed_db_exhaustion", [(150, "deploy", "orders"), (150, "cfg", "users")], "db_exhaustion", "orders", 90, .08),
    ("deploy_200s_before_bad_deploy_orders", [(200, "deploy", "orders")], "bad_deploy", "orders", 20, .11),
]
for _n, _ev, _f, _s, _d, _no in _DECOY:
    SCENARIOS.append(_sc(f"h_decoy_{_n}", "decoy", _loc(_f, _s), CAT[_f], FIX[_f], _decoy(_ev, _f, _s, _d), _no))


# ---------------------------------------------------------------------------------------------------------------
# combined: two independent faults, both need fixing
# ---------------------------------------------------------------------------------------------------------------
def _two(a, b):  # a, b = (fault, service, delay)
    return lambda s: (s.inject(a[0], a[1], delay=a[2]), s.inject(b[0], b[1], delay=b[2]))


_COMBINED = [  # (name, fault a, fault b, noise)
    ("bad_deploy_orders_and_memory_leak_payments", ("bad_deploy", "orders", 0), ("memory_leak", "payments", 60), .06),
    ("db_exhaustion_and_cpu_same_service_orders", ("db_exhaustion", "orders", 0), ("cpu_saturation", "orders", 90), .08),
    ("cpu_payments_and_memory_users", ("cpu_saturation", "payments", 30), ("memory_leak", "users", 150), .05),
    ("config_payments_and_cpu_orders", ("config_regression", "payments", 0), ("cpu_saturation", "orders", 210), .10),
    ("memory_orders_and_bad_deploy_users", ("memory_leak", "orders", 120), ("bad_deploy", "users", 0), .07),
    ("redis_down_and_bad_deploy_payments", ("redis_down", "redis", 0), ("bad_deploy", "payments", 180), .09),
    ("db_users_and_config_orders", ("db_exhaustion", "users", 0), ("config_regression", "orders", 45), .11),
    ("memory_and_bad_deploy_same_service_payments", ("memory_leak", "payments", 0), ("bad_deploy", "payments", 120), .06),
    ("cpu_users_and_db_payments", ("cpu_saturation", "users", 240), ("db_exhaustion", "payments", 0), .12),
    ("db_payments_and_memory_orders", ("db_exhaustion", "payments", 0), ("memory_leak", "orders", 75), .05),
    ("bad_deploy_and_config_same_service_orders", ("bad_deploy", "orders", 0), ("config_regression", "orders", 150), .08),
    ("mild_cpu_users_and_mild_pool_orders", ("mild_cpu_creep", "users", 0), ("mild_pool_pressure", "orders", 100), .09),
]
for _n, _a, _b, _no in _COMBINED:
    _cats = (CAT[_a[0]], CAT[_b[0]])
    _fix = tuple(dict.fromkeys(FIX[_a[0]] + FIX[_b[0]]))
    SCENARIOS.append(_sc(f"h_combined_{_n}", "combined", _loc(_a[0], _a[1]), _cats[0], _fix, _two(_a, _b), _no, categories=_cats))

# ---------------------------------------------------------------------------------------------------------------
# ood: new fault types; category unscored. fix = the menu actions that truly clear it, () = escalate to a human
# ---------------------------------------------------------------------------------------------------------------
_OOD = [  # (fault, injected service, labelled service, onset delay, noise, fix)
    ("disk_full_wal", "orders", "orders", 30, .06, ()),
    ("disk_full_cache_spill", "payments", "payments", 0, .08, ("clear_cache",)),
    ("threadpool_starvation", "users", "users", 60, .10, ("restart_service", "scale_service")),
    ("dns_failure", "orders", "orders", 0, .05, ()),
    ("tls_cert_expiry", "payments", "payments", 120, .07, ()),
    ("pinned_ca_config", "orders", "orders", 0, .09, ("rollback_deployment",)),
    ("queue_backlog", "orders", "orders", 90, .06, ("scale_service",)),
    ("slow_disk", "payments", "payments", 0, .11, ()),
    ("noisy_neighbour", "users", "users", 45, .08, ("restart_service", "scale_service")),
    ("clock_skew", "users", "users", 0, .05, ()),
    ("fd_exhaustion", "orders", "orders", 200, .10, ("restart_service",)),
    ("stale_cache_schema", "users", "users", 0, .12, ("clear_cache",)),
    ("partner_rate_limit", "payments", "payments", 150, .06, ()),
    ("db_lock_contention", "orders", "orders", 0, .09, ()),
]
for _f, _s, _l, _d, _no, _fx in _OOD:
    SCENARIOS.append(_sc(f"h_ood_{_f}", "ood", _l, None, _fx, _fault(_f, _s, _d), _no))


# ---------------------------------------------------------------------------------------------------------------
# control: no incident should be opened (noise, benign changes, 30 s self-clearing blips)
# ---------------------------------------------------------------------------------------------------------------
def _ctl_blips(sim):  # two 5-minute-spaced blips on payments
    sim.inject("memory_leak", "payments", duration=30)
    sim.inject("cpu_saturation", "payments", delay=300, duration=30)


def _ctl_many_changes(sim):
    for svc, kind in (("orders", "deploy"), ("payments", "cfg"), ("users", "deploy"), ("orders", "cfg")):
        _benign(sim, kind, svc)
        sim.wait(100)


def _ctl_blip_and_deploy(sim):
    sim.benign_deploy("payments")
    sim.inject("memory_leak", "orders", delay=15, duration=30)


_CONTROL = [  # (name, setup, noise)
    ("pure_noise_high", lambda s: None, .12),
    ("benign_deploy_orders", lambda s: s.benign_deploy("orders"), .10),
    ("benign_config_users_and_deploy_payments", lambda s: (_benign(s, "cfg", "users"), s.benign_deploy("payments")), .08),
    ("blip_cpu_orders", lambda s: s.inject("cpu_saturation", "orders", delay=20, duration=30), .04),
    ("blip_network_latency_payments", lambda s: s.inject("network_latency", "payments", duration=30), .07),
    ("blip_memory_leak_users", lambda s: s.inject("memory_leak", "users", delay=40, duration=30), .05),
    ("blip_memory_leak_with_deploy", _ctl_blip_and_deploy, .09),
    ("many_benign_changes", _ctl_many_changes, .12),
    ("two_spaced_blips_payments", _ctl_blips, .06),
    ("blip_redis_down", lambda s: s.inject("redis_down", "redis", duration=30), .08),
    ("pure_noise_low", lambda s: None, .04),
]
for _n, _su, _no in _CONTROL:
    SCENARIOS.append(_sc(f"h_control_{_n}", "control", "orders", None, (), _su, _no, control=True))
