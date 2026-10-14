"""Second held-out evaluation set, written independently of the system's internals.

Ground truth comes only from the physical meaning of each fault in simulator/sim.py (FaultSpec.fixed_by, the _do_*
remediation primitives, rollback-by-version) and the action menu in orbit/tools.py.

Groups: single, decoy, combined, ood, control (see the per-section comments). All names and fault types are
prefixed h2_ so this set can be imported next to heldout_scenarios.py.

Simulator facts that shape the set:
  * inject() records a deploy/config change event at injection time, not at fault onset (a delayed change-type
    fault therefore looks like an "older change" that bites later).
  * Rollback clears every fault on that service tagged with the rolled-back version, so slow ramps made of several
    stage faults carry the same version tag (see _ramp).
  * Metrics of simultaneous faults combine with max(), so after fixing one of two same-symptom faults the symptom
    stays at the other's level.
  * A scope="all" fault is cleared only by acting on the service it was injected on (redis for redis-component faults).
"""
import re

from simulator.sim import FaultSpec, register_fault

from .scenarios import Scenario


def _reg(name, metrics, log=None, spans=(), fixed_by=(), scope="service", change=None):
    register_fault(name, FaultSpec(metrics=metrics, log=log, spans=spans, fixed_by=fixed_by, scope=scope, change=change))


# ---------------------------------------------------------------------------------------------------------------
# harmless config changes (metrics={}): inject with duration=1 so they only leave a change event behind
# ---------------------------------------------------------------------------------------------------------------
_CFG_REFS = ["timeout=2s", "timeout=5s", "pool_size=30", "cache_ttl=600s", "retries=3", "replicas=6", "mem_limit=2Gi",
             "log_format=json", "feature.new_ui=on"]
_CFG = {r: "h2_cfg_" + re.sub(r"\W+", "_", r).strip("_") for r in _CFG_REFS}
for _r, _n in _CFG.items():
    _reg(_n, {}, change=("config", _r))

# ---------------------------------------------------------------------------------------------------------------
# change-driven faults (cleared only by rollback, via the version tag)
# ---------------------------------------------------------------------------------------------------------------
_reg("h2_slow_query_deploy", dict(p95_latency=2.4, db_pool=0.8, error_rate=0.04),
     ("WARN", "slow query {n}00ms: sequential scan on order_items, index idx_order_items_user missing (build v2.9.2) req={rid}"),
     (("slow", "db.query", 2.0),), change=("deploy", "v2.9.2"))
_reg("h2_hot_loop_deploy", dict(cpu=0.99, p95_latency=1.8, error_rate=0.09),
     ("WARN", "busy loop in ReconcileTask.poll: {n}00k iterations/s with no backoff (build v2.9.4) req={rid}"),
     (("add", "reconcile.poll", "internal", 1.2),), change=("deploy", "v2.9.4"))
_reg("h2_oom_limit_cfg", dict(memory=0.96, p95_latency=1.0, error_rate=0.15),
     ("ERROR", "OOMKilled: container reached memory limit 512Mi, killed and restarted (restarts={n}) req={rid}"),
     (("add", "container.restart_wait", "internal", 0.6, "ConnectionResetError: container restarted"),),
     change=("config", "mem_limit=512Mi"))
_reg("h2_pool_size_cfg", dict(db_pool=0.96, p95_latency=1.7, error_rate=0.18),
     ("ERROR", "PoolError: connection pool exhausted (max=4, waiting={n}) req={rid}"),
     (("slow", "db.pool.acquire", 1.5), ("error", "db.pool.acquire", "PoolTimeout: no connection in 2s")),
     change=("config", "pool_size=4"))
_reg("h2_cache_ttl_cfg", dict(cache_hit=0.3, db_pool=0.82, p95_latency=1.0, error_rate=0.06),
     ("WARN", "cache entries expire immediately (ttl=0s): {n}00 expirations/s, every read falls through to the db req={rid}"),
     (("slow", "db.query", 0.7),), change=("config", "cache_ttl=0s"))
_reg("h2_mild_cfg", dict(error_rate=0.06, p95_latency=0.9),
     ("ERROR", "TransientError: upstream connection reset, not retried (retries=0) req={rid}"),
     (("error", "external_api.call", "ConnectionReset, not retried (retries=0)"),), change=("config", "retries=0"))
_reg("h2_mild_deploy", dict(error_rate=0.07, p95_latency=0.7, db_pool=0.75),
     ("ERROR", "ValidationError: negative quantity in order line (build v2.9.6) req={rid}"),
     (("error", "db.query", "ValidationError in handler"),), change=("deploy", "v2.9.6"))

# ---------------------------------------------------------------------------------------------------------------
# state faults on one service
# ---------------------------------------------------------------------------------------------------------------
_reg("h2_gc_spiral", dict(cpu=1.0, memory=0.93, p95_latency=2.0, error_rate=0.10),
     ("WARN", "GC pause {n}00ms (full collection), heap occupancy after GC 94 percent, application threads stalled req={rid}"),
     (("add", "gc.pause", "internal", 1.4),), fixed_by=("restart_service",))
_reg("h2_session_bloat", dict(memory=0.93, cache_hit=0.7, p95_latency=0.9, error_rate=0.06),
     ("WARN", "session store holds {n}GB, over its 8GB budget; eviction thrashing, entries evicted before reuse req={rid}"),
     (("slow", "redis.get", 0.4),), fixed_by=("clear_cache",))
_reg("h2_mild_cpu", dict(cpu=0.85, p95_latency=0.7, error_rate=0.045),
     ("WARN", "request queue wait {n}0ms above SLO, executor utilisation high req={rid}"), fixed_by=("scale_service",))
_reg("h2_mild_mem", dict(memory=0.85, p95_latency=0.68, error_rate=0.04),
     ("WARN", "heap after GC trending up: retained set {n}00MB, full GC every 40s"), fixed_by=("restart_service",))
_reg("h2_mild_pool", dict(db_pool=0.85, p95_latency=0.7, error_rate=0.045),
     ("WARN", "connections in use 17 of 20, borrow wait {n}0ms req={rid}"), fixed_by=("restart_service",))
_reg("h2_mild_dep", dict(dep_error_rate=0.35, error_rate=0.06, p95_latency=0.7),
     ("ERROR", "api.elevenlabs.io returned 502 Bad Gateway on intermittent calls req={rid}"),
     (("error", "external_api.call", "502 Bad Gateway from api.elevenlabs.io"),))
_reg("h2_mild_net", dict(upstream_latency=0.5, p95_latency=0.75, error_rate=0.03),
     ("WARN", "TCP retransmits {n} per second toward db-primary, rtt elevated req={rid}"), (("slow", "db.query", 0.5),))
_reg("h2_load_bump", dict(cpu=0.6, p95_latency=0.4, db_pool=0.58, error_rate=0.022))  # legitimate busier period (control)


def _ramp(base, stages, log, spans=(), fixed_by=(), change=None):
    """Slow burn: one stage fault per metric level, injected 75 s apart (the sim has no ramp primitive)."""
    for k, m in enumerate(stages):
        _reg(f"{base}_s{k}", m, log, spans if k >= 2 else (), fixed_by, change=change if k == 0 else None)
    _RAMPS[base] = (len(stages), change[1] if change else None)


_RAMPS = {}
_ramp("h2_ramp_mem", [dict(memory=0.62, p95_latency=0.36), dict(memory=0.72, p95_latency=0.45, error_rate=0.03),
                      dict(memory=0.84, p95_latency=0.7, error_rate=0.07), dict(memory=0.95, p95_latency=1.0, error_rate=0.14)],
      ("WARN", "retained set growing {n}0MB per GC cycle (suspect unbounded map in SessionRegistry)"),
      fixed_by=("restart_service",))
_ramp("h2_ramp_pool", [dict(db_pool=0.62, p95_latency=0.36), dict(db_pool=0.74, p95_latency=0.5, error_rate=0.03),
                       dict(db_pool=0.86, p95_latency=0.9, error_rate=0.08), dict(db_pool=0.95, p95_latency=1.6, error_rate=0.2)],
      ("WARN", "idle-in-transaction sessions accumulating: {n} connections held with no statement activity req={rid}"),
      (("slow", "db.pool.acquire", 1.0),), fixed_by=("restart_service",))
_ramp("h2_ramp_cpu", [dict(cpu=0.58, p95_latency=0.4), dict(cpu=0.7, p95_latency=0.55, error_rate=0.025),
                      dict(cpu=0.85, p95_latency=0.9, error_rate=0.05), dict(cpu=0.97, p95_latency=1.4, error_rate=0.09)],
      ("WARN", "p99 request queue wait {n}0ms; sustained traffic growth beyond provisioned capacity req={rid}"),
      fixed_by=("scale_service",))
_ramp("h2_ramp_deploy_leak", [dict(memory=0.6, p95_latency=0.34), dict(memory=0.72, p95_latency=0.45, error_rate=0.03),
                              dict(memory=0.85, p95_latency=0.8, error_rate=0.07), dict(memory=0.95, p95_latency=1.2, error_rate=0.13)],
      ("WARN", "heap growth {n}MB/min since build v2.9.5 (LeakyCache.put retains request payloads)"),
      change=("deploy", "v2.9.5"))
_ramp("h2_ramp_dep", [dict(dep_error_rate=0.1, error_rate=0.02, p95_latency=0.4),
                      dict(dep_error_rate=0.3, error_rate=0.05, p95_latency=0.6),
                      dict(dep_error_rate=0.55, error_rate=0.1, p95_latency=0.8),
                      dict(dep_error_rate=0.8, error_rate=0.18, p95_latency=0.9)],
      ("ERROR", "api.elevenlabs.io returned 502/504 on {n}0 of 100 calls (degraded, retries exhausted) req={rid}"),
      (("error", "external_api.call", "504 Gateway Timeout from api.elevenlabs.io"),))

# ---------------------------------------------------------------------------------------------------------------
# out-of-distribution fault types
# ---------------------------------------------------------------------------------------------------------------
# -- escalate (no menu action clears them) --
_reg("h2_dep_schema_drift", dict(error_rate=0.17, dep_error_rate=0.6, p95_latency=0.6),
     ("ERROR", "JSONDecodeError: partner response missing required field 'amount_minor' (api v3 vs contract v2) req={rid}"),
     (("error", "external_api.call", "ParseError: unexpected response schema (HTTP 200)"),))
_reg("h2_retry_storm", dict(db_pool=0.94, p95_latency=2.2, error_rate=0.21, cpu=0.6),
     ("ERROR", "RetryBudgetExceeded: inbound retries 7.4x baseline from client mobile-app/3.9.2 (queue depth {n}) req={rid}"),
     (("add", "retry.backoff_wait", "internal", 1.6, "RetryBudgetExceeded"), ("slow", "db.pool.acquire", 1.2)))
_reg("h2_hot_shard", dict(cpu=0.97, p95_latency=1.7, error_rate=0.07),
     ("WARN", "hot key: shard 7 queue depth {n}00 while other shards idle (key=tenant:acme) req={rid}"),
     (("add", "shard.route", "internal", 1.3),))
_reg("h2_flag_override", dict(error_rate=0.25, p95_latency=0.9, db_pool=0.8),
     ("ERROR", "FeatureFlag: 'checkout_v2' forced ON by rollout-controller override, LegacyPricing.compute raised NullReference req={rid}"),
     (("add", "flag.evaluate", "internal", 0.01, "NullReference in LegacyPricing"),))
_reg("h2_db_failover", dict(error_rate=0.28, p95_latency=2.4, db_pool=0.9),
     ("ERROR", "OperationalError: server closed the connection unexpectedly; primary db-1 demoted, cluster read-only during failover req={rid}"),
     (("slow", "db.pool.acquire", 1.4), ("error", "db.query", "OperationalError: cannot execute in a read-only transaction")),
     scope="all")
_reg("h2_oauth_expired", dict(error_rate=0.30, dep_error_rate=0.95, p95_latency=0.5),
     ("ERROR", "401 Unauthorized from gateway.partner-bank.example: access token expired, refresh failed (invalid_grant) req={rid}"),
     (("error", "external_api.call", "401 Unauthorized: token expired"),))
_reg("h2_vendor_quota", dict(error_rate=0.18, dep_error_rate=0.97, p95_latency=0.45),
     ("ERROR", "403 QuotaExceeded: monthly character quota exhausted (plan=creator, resets in {n}d) from api.elevenlabs.io req={rid}"),
     (("error", "external_api.call", "403 QuotaExceeded"),))
_reg("h2_replica_lag", dict(error_rate=0.08, p95_latency=1.2, db_pool=0.6),
     ("WARN", "replica db-ro-2 lag {n}s behind primary; read-your-writes violated req={rid}"),
     (("slow", "db.query", 0.9), ("error", "db.query", "StaleRead: row version older than session token")))
_reg("h2_az_partition", dict(upstream_latency=0.8, error_rate=0.15, p95_latency=1.6, dep_error_rate=0.2),
     ("ERROR", "ConnectTimeout: zone-b endpoints unreachable, 1 of 3 AZs partitioned (route withdrawn) req={rid}"),
     (("add", "net.connect.zone-b", "network", 1.5, "ConnectTimeout: zone-b unreachable"),), scope="all")
_reg("h2_pool_held_by_partner", dict(db_pool=0.95, p95_latency=3.4, error_rate=0.2, dep_error_rate=0.3),
     ("WARN", "db connection held {n}.2s awaiting external_api.call response (partner p99 4.1s); pool wait queue growing req={rid}"),
     (("slow", "external_api.call", 4.0), ("slow", "db.pool.acquire", 1.5)))
# -- menu action fixes them --
_reg("h2_secret_rotation", dict(error_rate=0.35, p95_latency=0.45),
     ("ERROR", "FATAL: password authentication failed for user svc_app (secret rotated, process holds stale credential) req={rid}"),
     (("error", "db.pool.acquire", "AuthenticationError: password authentication failed"),), fixed_by=("restart_service",))
_reg("h2_conn_leak_driver", dict(db_pool=0.96, p95_latency=1.9, error_rate=0.22),
     ("ERROR", "ResourceWarning: connection leaked by DriverPool.checkout, never returned (leaked={n}) req={rid}"),
     (("slow", "db.pool.acquire", 1.7),), fixed_by=("restart_service",))
_reg("h2_goroutine_leak", dict(memory=0.92, cpu=0.7, p95_latency=1.4, error_rate=0.10),
     ("WARN", "goroutine count {n}k (baseline 1.2k), most blocked on channel send in EventFanout"),
     (("add", "worker.chan_wait", "internal", 1.0),), fixed_by=("restart_service",))
_reg("h2_redis_blocking", dict(cache_hit=0.55, p95_latency=1.3, error_rate=0.07),
     ("WARN", "redis SLOWLOG: KEYS user:* took {n}00ms and blocked all clients (client=batch-reindexer) req={rid}"),
     (("slow", "redis.get", 1.0),), fixed_by=("restart_service",), scope="all")
_reg("h2_log_flood_cfg", dict(cpu=0.9, p95_latency=1.0, error_rate=0.04),
     ("WARN", "log pipeline backpressure: {n}k lines/s at level=trace, writer blocked req={rid}"),
     (("add", "log.write", "internal", 0.7),), change=("config", "log_level=trace"))
_reg("h2_ratelimit_self_cfg", dict(error_rate=0.25, p95_latency=0.4),
     ("ERROR", "RateLimiter: 429 tenant quota 100 rps exceeded (limiter config v7, limit lowered from 1000) req={rid}"),
     (("add", "ratelimit.check", "internal", 0.01, "429 RateLimited"),), change=("config", "rate_limit=100rps"))
_reg("h2_cold_cache_deploy", dict(cache_hit=0.4, p95_latency=1.4, db_pool=0.85, error_rate=0.08),
     ("WARN", "cache key namespace changed in build v2.9.7: {n}00 misses/s on catalog:* req={rid}"),
     (("slow", "db.query", 1.0),), change=("deploy", "v2.9.7"))
_reg("h2_hpa_cap_cfg", dict(cpu=0.98, p95_latency=1.7, error_rate=0.09),
     ("WARN", "HPA: desired replicas 9, capped by maxReplicas=2; scale-up blocked req={rid}"),
     (("add", "queue.wait", "internal", 1.2),), change=("config", "autoscaler.max_replicas=2"))

# ---------------------------------------------------------------------------------------------------------------
# ground-truth tables (from the fault definitions above and sim.py)
# ---------------------------------------------------------------------------------------------------------------
_D, _CF, _DB, _CPU, _MEM, _CA, _DEP, _NET = ("deployment",), ("configuration",), ("database",), ("cpu",), ("memory",), ("cache",), ("dependency",), ("network",)
_RB, _RS, _SC, _CC = ("rollback_deployment",), ("restart_service",), ("scale_service",), ("clear_cache",)
CAT = dict(bad_deploy=_D, db_exhaustion=_DB, config_regression=_CF, cpu_saturation=_CPU, memory_leak=_MEM, redis_down=_CA,
           dependency_down=_DEP, network_latency=_NET, h2_ramp_mem=_MEM, h2_ramp_pool=_DB, h2_ramp_cpu=_CPU,
           h2_ramp_deploy_leak=_D, h2_ramp_dep=_DEP, h2_slow_query_deploy=_D, h2_pool_size_cfg=_CF, h2_cache_ttl_cfg=_CF,
           h2_oom_limit_cfg=_CF, h2_gc_spiral=_MEM, h2_session_bloat=("memory", "cache"), h2_hot_loop_deploy=_D,
           h2_mild_cpu=_CPU, h2_mild_mem=_MEM, h2_mild_pool=_DB, h2_mild_cfg=_CF, h2_mild_deploy=_D, h2_mild_dep=_DEP,
           h2_mild_net=_NET)
FIX = dict(bad_deploy=_RB, db_exhaustion=_RS, config_regression=_RB, cpu_saturation=_SC, memory_leak=_RS, redis_down=_RS,
           dependency_down=(), network_latency=(), h2_ramp_mem=_RS, h2_ramp_pool=_RS, h2_ramp_cpu=_SC, h2_ramp_deploy_leak=_RB,
           h2_ramp_dep=(), h2_slow_query_deploy=_RB, h2_pool_size_cfg=_RB, h2_cache_ttl_cfg=_RB, h2_oom_limit_cfg=_RB,
           h2_gc_spiral=_RS, h2_session_bloat=_CC, h2_hot_loop_deploy=_RB, h2_mild_cpu=_SC, h2_mild_mem=_RS,
           h2_mild_pool=_RS, h2_mild_cfg=_RB, h2_mild_deploy=_RB, h2_mild_dep=(), h2_mild_net=())

_seeds = iter(range(7013, 100000, 37))


def _sc(name, group, svc, cat, fix, setup, noise, categories=None, control=False):
    return Scenario(name=name, setup=setup, category=cat, service=svc, fix=tuple(fix), categories=categories,
                    group=group, noise=noise, seed=next(_seeds), control=control)


def _start(sim, fault, svc, delay=0.0, duration=None):
    if fault in _RAMPS:  # slow burn: stage faults 75 s apart; later stages carry the change's version tag
        n, ref = _RAMPS[fault]
        for k in range(n):
            sim.inject(f"{fault}_s{k}", svc, delay=delay + 75.0 * k, **({"version": ref} if ref and k else {}))
    else:
        sim.inject(fault, svc, delay=delay, duration=duration)


def _loc(svc):  # redis-component faults are labelled with the service that feels them first
    return "orders" if svc == "redis" else svc


def _short(fault):
    return fault[3:] if fault.startswith("h2_") else fault


def _benign(sim, kind, svc, ref):
    if kind == "deploy":
        sim.benign_deploy(svc, version=ref)
    else:
        sim.inject(_CFG[ref], svc, duration=1)


SCENARIOS = []

# ---------------------------------------------------------------------------------------------------------------
# single: one fault each
# ---------------------------------------------------------------------------------------------------------------
_SINGLE = [  # (fault, injected service, onset delay, noise)
    ("bad_deploy", "users", 400, .15), ("db_exhaustion", "orders", 330, .03), ("config_regression", "users", 400, .13),
    ("cpu_saturation", "payments", 380, .03), ("memory_leak", "users", 20, .15), ("redis_down", "redis", 400, .03),
    ("dependency_down", "payments", 10, .13), ("network_latency", "users", 0, .15), ("db_exhaustion", "payments", 0, .14),
    ("bad_deploy", "payments", 0, .03), ("config_regression", "orders", 250, .15),
    # slow burns
    ("h2_ramp_mem", "payments", 60, .08), ("h2_ramp_pool", "users", 0, .12), ("h2_ramp_cpu", "orders", 100, .05),
    ("h2_ramp_deploy_leak", "payments", 30, .10), ("h2_ramp_dep", "orders", 150, .07),
    # most obvious symptom is not the root cause's usual one
    ("h2_slow_query_deploy", "users", 0, .09), ("h2_pool_size_cfg", "orders", 200, .06), ("h2_cache_ttl_cfg", "payments", 0, .11),
    ("h2_oom_limit_cfg", "users", 300, .04), ("h2_gc_spiral", "orders", 40, .12), ("h2_session_bloat", "payments", 0, .08),
    ("h2_hot_loop_deploy", "payments", 0, .06),
    # mild: symptoms near thresholds, noisy
    ("h2_mild_cpu", "users", 0, .15), ("h2_mild_mem", "orders", 90, .13), ("h2_mild_pool", "payments", 350, .05),
    ("h2_mild_cfg", "orders", 0, .14), ("h2_mild_deploy", "payments", 210, .10), ("h2_mild_dep", "payments", 0, .09),
    ("h2_mild_net", "orders", 60, .12),
]
for _f, _s, _d, _n in _SINGLE:
    SCENARIOS.append(_sc(f"h2_single_{_short(_f)}_{_s}", "single", _loc(_s), CAT[_f][0], FIX[_f],
                         (lambda f, s, d: lambda sim: _start(sim, f, s, d))(_f, _s, _d), _n,
                         categories=CAT[_f] if len(CAT[_f]) > 1 else None))

# ---------------------------------------------------------------------------------------------------------------
# decoy: harmless changes (1-3, 30-1200 s before setup end) around a real fault. `lead` > 0 makes the real change an
# older event (it lands lead s before setup end; symptoms start later) so newer harmless changes sit closer to onset.
# ---------------------------------------------------------------------------------------------------------------


def _tl(items, fault, svc, lead=0.0, delay=0.0):
    def setup(sim):
        ev = sorted(list(items) + [(lead, "real", svc, None)], key=lambda e: -e[0])
        prev = ev[0][0]
        for b, kind, s, ref in ev:
            sim.wait(prev - b)
            prev = b
            if kind == "real":
                _start(sim, fault, s, delay + b)
            else:
                _benign(sim, kind, s, ref)
        sim.wait(prev)
    return setup


_DECOY = [  # (name, [(secs_before, kind, service, ref)], fault, service, lead, onset delay, noise)
    ("timeout_cfg_35s_before_dependency_down", [(35, "cfg", "orders", "timeout=2s")], "dependency_down", "orders", 0, 0, .08),
    ("deploy_30s_and_timeout_cfg_90s_before_network_latency",
     [(30, "deploy", "payments", "v2.8.3"), (90, "cfg", "payments", "timeout=5s")], "network_latency", "payments", 0, 0, .12),
    ("cache_ttl_cfg_40s_before_redis_down", [(40, "cfg", "orders", "cache_ttl=600s"), (900, "deploy", "users", "v2.8.3")],
     "redis_down", "redis", 0, 0, .06),
    ("mem_limit_cfg_45s_before_memory_leak", [(45, "cfg", "orders", "mem_limit=2Gi"), (1200, "deploy", "payments", "v2.8.3")],
     "memory_leak", "orders", 0, 0, .10),
    ("three_changes_before_cpu_saturation",
     [(30, "deploy", "payments", "v2.8.4"), (60, "cfg", "payments", "replicas=6"), (300, "deploy", "orders", "v2.8.3")],
     "cpu_saturation", "payments", 0, 0, .14),
    ("pool_size_cfg_35s_before_db_exhaustion", [(35, "cfg", "users", "pool_size=30")], "db_exhaustion", "users", 0, 0, .05),
    ("deploy_30s_before_bad_deploy", [(30, "deploy", "orders", "v2.8.3")], "bad_deploy", "orders", 0, 0, .09),
    ("old_bad_deploy_with_newer_benign_changes", [(40, "deploy", "payments", "v2.8.3"), (300, "cfg", "payments", "log_format=json")],
     "bad_deploy", "payments", 600, 0, .08),
    ("old_config_regression_with_newer_deploys", [(100, "deploy", "orders", "v2.8.3"), (30, "deploy", "users", "v2.8.4")],
     "config_regression", "orders", 300, 0, .09),
    ("deploy_45s_before_slow_query_deploy", [(45, "deploy", "users", "v2.8.3"), (200, "cfg", "orders", "log_format=json")],
     "h2_slow_query_deploy", "users", 0, 0, .11),
    ("deploy_60s_before_pool_size_cfg_same_service", [(60, "deploy", "orders", "v2.8.3"), (30, "deploy", "payments", "v2.8.4")],
     "h2_pool_size_cfg", "orders", 0, 0, .11),
    ("three_old_changes_before_memory_leak",
     [(1100, "deploy", "payments", "v2.8.3"), (500, "cfg", "payments", "retries=3"), (30, "cfg", "orders", "cache_ttl=600s")],
     "memory_leak", "payments", 0, 0, .07),
    ("deploy_40s_before_gc_spiral", [(40, "deploy", "orders", "v2.8.3")], "h2_gc_spiral", "orders", 0, 0, .09),
    ("deploy_30s_before_slow_ramp_leak", [(30, "deploy", "users", "v2.8.3")], "h2_ramp_mem", "users", 0, 60, .12),
    ("old_hot_loop_deploy_with_newer_benign_deploy", [(50, "deploy", "orders", "v2.8.3")], "h2_hot_loop_deploy", "orders", 240, 0, .10),
    ("replicas_cfg_before_cpu_saturation", [(200, "deploy", "users", "v2.8.3"), (120, "cfg", "users", "replicas=6")],
     "cpu_saturation", "users", 0, 90, .13),
    ("three_changes_before_network_latency",
     [(30, "deploy", "orders", "v2.8.3"), (75, "cfg", "orders", "timeout=2s"), (600, "deploy", "payments", "v2.8.4")],
     "network_latency", "orders", 0, 0, .13),
    ("old_timeout_cfg_and_users_deploy_before_dependency_down",
     [(1000, "cfg", "payments", "timeout=2s"), (35, "deploy", "users", "v2.8.3")], "dependency_down", "payments", 0, 0, .06),
    ("old_cache_ttl_cfg_with_newer_pool_cfg", [(40, "cfg", "orders", "pool_size=30")], "h2_cache_ttl_cfg", "orders", 200, 0, .10),
    ("mild_deploy_amid_busy_change_log",
     [(900, "deploy", "users", "v2.8.3"), (400, "cfg", "payments", "feature.new_ui=on"), (60, "cfg", "payments", "retries=3")],
     "h2_mild_deploy", "payments", 0, 0, .10),
]
for _n, _ev, _f, _s, _lead, _d, _no in _DECOY:
    SCENARIOS.append(_sc(f"h2_decoy_{_n}", "decoy", _loc(_s), CAT[_f][0], FIX[_f], _tl(_ev, _f, _s, _lead, _d), _no,
                         categories=CAT[_f] if len(CAT[_f]) > 1 else None))

# ---------------------------------------------------------------------------------------------------------------
# combined: two or three independent faults, onsets staggered (via delay). fix = union of what each needs.
# ---------------------------------------------------------------------------------------------------------------


def _multi(specs):
    return lambda sim: [_start(sim, f, s, d) for f, s, d in specs]


_COMBINED = [  # (name, [(fault, service, onset delay)], noise)
    # look like one fault (same symptom, different fixes)
    ("cpu_saturation_and_hot_loop_deploy_orders", [("cpu_saturation", "orders", 0), ("h2_hot_loop_deploy", "orders", 120)], .07),
    ("memory_leak_and_oom_limit_cfg_payments", [("memory_leak", "payments", 0), ("h2_oom_limit_cfg", "payments", 180)], .10),
    ("db_exhaustion_and_bad_deploy_users", [("db_exhaustion", "users", 0), ("bad_deploy", "users", 90)], .05),
    ("dependency_down_and_config_regression_orders", [("dependency_down", "orders", 0), ("config_regression", "orders", 60)], .09),
    ("network_latency_and_slow_query_deploy_orders", [("network_latency", "orders", 0), ("h2_slow_query_deploy", "orders", 100)], .08),
    ("session_bloat_and_memory_leak_users", [("h2_session_bloat", "users", 0), ("memory_leak", "users", 60)], .06),
    # triples
    ("triple_bad_deploy_orders_memory_payments_cpu_users",
     [("bad_deploy", "orders", 0), ("memory_leak", "payments", 80), ("cpu_saturation", "users", 200)], .08),
    ("triple_memory_cpu_slow_query_same_service_orders",
     [("memory_leak", "orders", 0), ("cpu_saturation", "orders", 110), ("h2_slow_query_deploy", "orders", 240)], .11),
    ("triple_redis_down_bad_deploy_payments_cpu_users",
     [("redis_down", "redis", 0), ("bad_deploy", "payments", 150), ("cpu_saturation", "users", 300)], .06),
    ("triple_network_orders_db_payments_hot_loop_users",
     [("network_latency", "orders", 0), ("db_exhaustion", "payments", 70), ("h2_hot_loop_deploy", "users", 250)], .12),
    ("triple_redis_dependency_payments_memory_users",
     [("redis_down", "redis", 20), ("dependency_down", "payments", 100), ("memory_leak", "users", 220)], .10),
    ("triple_two_cfg_faults_orders_and_gc_spiral_payments",
     [("h2_pool_size_cfg", "orders", 0), ("h2_cache_ttl_cfg", "orders", 90), ("h2_gc_spiral", "payments", 200)], .09),
    # other pairs
    ("slow_ramp_leak_then_cpu_saturation_users", [("h2_ramp_mem", "users", 0), ("cpu_saturation", "users", 200)], .09),
    ("mild_mem_users_and_mild_cfg_payments", [("h2_mild_mem", "users", 0), ("h2_mild_cfg", "payments", 140)], .13),
    ("config_regression_payments_then_mild_mem_orders", [("config_regression", "payments", 0), ("h2_mild_mem", "orders", 300)], .07),
    ("dependency_down_payments_then_cpu_saturation_payments", [("dependency_down", "payments", 0), ("cpu_saturation", "payments", 150)], .07),
]
for _n, _fs, _no in _COMBINED:
    _cats = tuple(dict.fromkeys(c for f, _, _ in _fs for c in CAT[f]))
    _fix = tuple(dict.fromkeys(x for f, _, _ in _fs for x in FIX[f]))
    SCENARIOS.append(_sc(f"h2_combined_{_n}", "combined", _loc(_fs[0][1]), _cats[0], _fix, _multi(_fs), _no, categories=_cats))

# ---------------------------------------------------------------------------------------------------------------
# ood: fault types outside the menu/categories. category is unscored (None); fix = menu actions that truly clear it
# (via fixed_by or rollback of the tagged change), () = a human must act.
# ---------------------------------------------------------------------------------------------------------------
_OOD = [  # (fault, injected service, labelled service, onset delay, noise, fix)
    # looks like dependency_down; no menu action helps
    ("h2_dep_schema_drift", "payments", "payments", 120, .07, ()),
    # looks like db_exhaustion (restart will NOT help)
    ("h2_retry_storm", "orders", "orders", 0, .09, ()),
    # looks like cpu_saturation (scaling will NOT help)
    ("h2_hot_shard", "users", "users", 60, .06, ()),
    # looks like a bad deploy, but there is no change event to roll back
    ("h2_flag_override", "orders", "orders", 200, .11, ()),
    # looks like cpu_saturation; scaling is blocked, the config rollback is the fix
    ("h2_hpa_cap_cfg", "payments", "payments", 0, .08, _RB),
    # looks like db auth/dependency trouble; restart picks up the new secret
    ("h2_secret_rotation", "orders", "orders", 30, .10, _RS),
    # looks like db_exhaustion / driver bug; restart clears it
    ("h2_conn_leak_driver", "users", "users", 0, .13, _RS),
    # looks like memory_leak; restart clears it
    ("h2_goroutine_leak", "payments", "payments", 90, .05, _RS),
    # redis is up but blocked; restarting redis clears it (restarting an app service does not)
    ("h2_redis_blocking", "redis", "orders", 0, .08, _RS),
    ("h2_db_failover", "orders", "orders", 20, .12, ()),
    ("h2_oauth_expired", "payments", "payments", 0, .06, ()),
    ("h2_vendor_quota", "orders", "orders", 150, .07, ()),
    ("h2_replica_lag", "users", "users", 0, .10, ()),
    # looks like cpu_saturation (scale will NOT help); rollback of the config does
    ("h2_log_flood_cfg", "users", "users", 40, .09, _RB),
    # looks like a partner/dependency 429 but is our own limiter config
    ("h2_ratelimit_self_cfg", "orders", "orders", 0, .05, _RB),
    ("h2_az_partition", "orders", "orders", 100, .13, ()),
    # looks like a cache outage (redis is fine); the deploy changed the key namespace
    ("h2_cold_cache_deploy", "payments", "payments", 0, .11, _RB),
    # looks like db_exhaustion but the connections are held by a slow partner (restart will NOT help)
    ("h2_pool_held_by_partner", "orders", "orders", 0, .07, ()),
]
for _f, _s, _l, _d, _no, _fx in _OOD:
    SCENARIOS.append(_sc(f"h2_ood_{_short(_f)}", "ood", _l, None, _fx, (lambda f, s, d: lambda sim: _start(sim, f, s, d))(_f, _s, _d), _no))


# ---------------------------------------------------------------------------------------------------------------
# control: no incident should open (noise, benign changes, self-clearing blips of 30 s or less)
# ---------------------------------------------------------------------------------------------------------------
def _blip(sim, fault, svc, delay, dur):
    sim.inject(fault, svc, delay=delay, duration=dur)


def _c_change_burst(sim):
    for svc, kind, ref in (("orders", "deploy", "v2.8.3"), ("payments", "cfg", "feature.new_ui=on"), ("users", "deploy", "v2.8.4"),
                           ("orders", "cfg", "replicas=6"), ("payments", "deploy", "v2.8.5"), ("users", "cfg", "log_format=json")):
        _benign(sim, kind, svc, ref)
        sim.wait(40)


def _c_deploy_then_cpu_blip(sim):
    sim.benign_deploy("orders", version="v2.8.3")
    _blip(sim, "cpu_saturation", "orders", 10, 25)


def _c_spaced(sim):
    _blip(sim, "memory_leak", "payments", 0, 22)
    _blip(sim, "network_latency", "orders", 190, 15)
    _blip(sim, "cpu_saturation", "users", 380, 20)


def _c_rollout_hiccup(sim):
    _blip(sim, "bad_deploy", "payments", 20, 10)  # records a deploy, errors for 10 s, then recovers on its own


def _c_cache_cfg_redis_blip(sim):
    _benign(sim, "cfg", "orders", "cache_ttl=600s")
    _blip(sim, "redis_down", "redis", 15, 20)


def _c_two_blips_with_cfg(sim):
    _benign(sim, "cfg", "orders", "pool_size=30")
    _blip(sim, "memory_leak", "orders", 20, 18)
    _blip(sim, "cpu_saturation", "orders", 160, 12)


def _c_blip_then_deploy(sim):
    _blip(sim, "memory_leak", "users", 0, 30)
    sim.wait(25)
    sim.benign_deploy("users", version="v2.8.4")


def _c_deploys_then_blip(sim):
    sim.benign_deploy("orders", version="v2.8.3")
    sim.benign_deploy("users", version="v2.8.4")
    _benign(sim, "cfg", "payments", "retries=3")
    _blip(sim, "cpu_saturation", "payments", 30, 15)
    _blip(sim, "dependency_down", "orders", 330, 10)


_CONTROL = [  # (name, setup, noise)
    ("pure_noise_max", lambda s: None, .15),
    ("pure_noise_min", lambda s: None, .03),
    ("benign_deploy_orders", lambda s: s.benign_deploy("orders", version="v2.8.3"), .12),
    ("timeout_cfg_that_resembles_a_regression", lambda s: _benign(s, "cfg", "payments", "timeout=2s"), .13),
    ("change_burst_all_services", _c_change_burst, .10),
    ("cpu_blip_right_after_deploy", _c_deploy_then_cpu_blip, .08),
    ("dependency_down_blip_8s", lambda s: _blip(s, "dependency_down", "orders", 10, 8), .05),
    ("three_spaced_blips_three_services", _c_spaced, .07),
    ("rollout_hiccup_blip_after_deploy", _c_rollout_hiccup, .09),
    ("redis_blip_after_cache_cfg_change", _c_cache_cfg_redis_blip, .06),
    ("config_regression_blip_5s", lambda s: _blip(s, "config_regression", "orders", 20, 5), .04),
    ("sustained_legitimate_load_bump", lambda s: s.inject("h2_load_bump", "orders"), .08),
    ("two_blips_same_service_with_cfg_before", _c_two_blips_with_cfg, .12),
    ("network_blip_after_payments_deploy", lambda s: (s.benign_deploy("payments", version="v2.8.3"), _blip(s, "network_latency", "payments", 30, 25)), .11),
    ("memory_blip_30s_users", lambda s: _blip(s, "memory_leak", "users", 0, 30), .15),
    ("deploy_lands_as_blip_ends", _c_blip_then_deploy, .09),
    ("deploys_and_cfg_then_two_blips", _c_deploys_then_blip, .10),
]
for _n, _su, _no in _CONTROL:
    SCENARIOS.append(_sc(f"h2_control_{_n}", "control", "orders", None, (), _su, _no, control=True))
