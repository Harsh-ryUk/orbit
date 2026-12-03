"""Independent observable-root, active-workload, and external-memory cases."""
import hashlib
from dataclasses import dataclass
from typing import Callable
from simulator.sim import FaultSpec, register_fault


@dataclass
class Scenario:
    name: str
    setup: Callable
    category: str
    service: str
    fix: tuple = ()
    categories: tuple = None
    group: str = "heldout24"
    noise: float = 0.0
    seed: int = 0
    control: bool = False


SCENARIOS = []
_PROFILES = {
    "memory": dict(error_rate=.40, p95_latency=1.55, memory=.985),
    "db": dict(error_rate=.40, p95_latency=2.15, db_pool=.97),
    "healthy": {},
}


def _add(name, svc, category, group, profile, log, operation, proof,
         fixes=(), change=None, later=False, incidental=False, span_only=False, control=False,
         lifecycle=None):
    key = "heldout24_" + name
    edits = (("slow", "db.pool.acquire", 1.85),) if profile == "db" else ()
    edits += (("add", operation, "internal", 1.4, proof),)
    if lifecycle:
        edits += (("add", lifecycle[0], "internal", .01, lifecycle[1]),)
    raw = log if span_only else log + "; " + proof
    template = raw.replace("{", "{{").replace("}", "}}").replace("{{rid}}", "{rid}").replace("{{n}}", "{n}")
    register_fault(key, FaultSpec(metrics=_PROFILES[profile], log=("INFO" if control else "ERROR", template),
                                 spans=edits, fixed_by=fixes, change=change))

    def setup(sim):
        sim.inject(key, svc)
        if incidental:
            sim.wait(40)
            sim.benign_deploy(svc, "v16.3.0-badges")
        if later:
            for release in ("v16.2.1-assets", "v16.2.2-assets"):
                sim.wait(65)
                sim.benign_deploy(svc, release)
        if control:
            sim._logs.append(dict(t=sim.now(), service=svc, level="INFO",
                                  msg=template.format(rid="healthy-scope", n=14)))

    SCENARIOS.append(Scenario(name, setup, category, svc, fixes,
                              group=group, seed=2400 + len(SCENARIOS), control=control))


# Runtime snapshots expose concrete process-owned root paths and matching ended
# work identities, rather than relying on object names or a generic heap gauge.
_LOCAL = [
    ("owned_glyph_mesh_archive", "orders", "GlyphMeshArchive.reap", "completedGlyphJobs", "glyph vertex arrays", "render-job-17"),
    ("owned_pdf_path_store", "payments", "PdfPathStore.cleanup", "finishedReceiptPaths", "PDF vector path buffers", "receipt-job-22"),
    ("owned_user_color_cube", "users", "ColorCubeHistory.drain", "endedAvatarJobs", "decoded color lookup cubes", "avatar-job-31"),
    ("owned_order_routing_tensor", "orders", "RoutingTensorHistory.remove", "completedRouteEvaluations", "routing feature tensors", "route-eval-44"),
    ("owned_payment_token_arena", "payments", "TokenArenaQueue.reap", "finishedPaymentParsers", "parser token arenas", "payment-parse-52"),
    ("owned_profile_kd_tree", "users", "KdTreeArchive.cleanup", "completedProfileSearches", "profile search KD-tree nodes", "profile-search-68"),
    ("owned_order_waveform_cache", "orders", "WaveformHistory.evict", "endedPreviewRequests", "waveform sample planes", "preview-req-73"),
    ("owned_receipt_outline_roots", "payments", "OutlineRoots.flush", "completedReceiptOutlines", "font outline graphs", "outline-job-89"),
    ("owned_user_face_landmarks", "users", "LandmarkArchive.reap", "finishedFacePreviewJobs", "landmark inference matrices", "face-job-95"),
    ("owned_order_diff_arena", "orders", "DiffArenaHistory.cleanup", "completedOrderDiffs", "order comparison arenas", "order-diff-108"),
    ("owned_payment_xml_dom", "payments", "XmlDomHistory.remove", "endedReceiptDocuments", "parsed XML DOM trees", "receipt-doc-111"),
    ("owned_user_image_tiles", "users", "ImageTileDisposal.drain", "finishedImageTileBatches", "decoded image tile buffers", "tile-batch-124"),
    ("owned_order_sparse_vectors", "orders", "SparseVectorHistory.evict", "completedRankingBatches", "sparse feature vector arrays", "ranking-batch-135"),
    ("owned_payment_curve_points", "payments", "CurvePointQueue.cleanup", "finishedLayoutRuns", "layout curve point arrays", "layout-run-146"),
    ("owned_user_text_layout", "users", "TextLayoutArchive.reap", "completedTextPreviews", "text shaping layout graphs", "text-preview-153"),
    ("owned_order_compress_dictionary", "orders", "DictionaryArchive.remove", "endedExportChunks", "compression dictionaries", "export-chunk-167"),
]
for i, (name, svc, operation, collection, objects, owner) in enumerate(_LOCAL):
    address = "0x" + format(0xA1000 + i * 0x100, "x")
    pid = 4100 + i
    root = "service_process[" + str(pid) + "]." + collection + "[" + owner + "].payload"
    proof = ("runtime.heap_snapshot pid=" + str(pid) + " process_role=service_main service=" + svc +
             " live_heap_after_full_gc=98%; object=" + address + " type=" + objects + " retained_bytes=83886080" +
             " root_path=" + root + " owner_scope=" + owner + " owner_state=finished active_work=0; " +
             "object retained at same root after 3 full GCs; completion ledger confirms work ended and local disposal consumer exited; source and policy hashes unchanged")
    life = ("OwnerLedger." + owner + ".complete", "owner_scope=" + owner + " completion_record=acknowledged state=finished active_operations=0 retained_object=" + address + " root_pid=" + str(pid))
    _add(name, svc, "memory", "owned_memory", "memory",
         "application allocator near limit req={rid}; process heap probe verified", operation, proof,
         fixes=("restart_service",), incidental=i >= 8, span_only=i % 3 == 1, lifecycle=life)


_UNRESOLVED = [
    ("active_export_arrays", "orders", "ActiveExport.sample", "large arrays are rooted by currently running export scope state=running active_work=1; no completed-work retention observed; continuing workload refills memory after process turnover"),
    ("active_receipt_mesh", "payments", "ActiveLayout.sample", "layout mesh owner job is still executing and requests are legitimately in flight; live working set large, not observed after job completion; no completed-root leak proof"),
    ("active_user_inference", "users", "ActiveInference.sample", "feature tensors belong to active inference batch; completion marker absent because batch still running; high heap alone does not identify stale retained owners"),
    ("remote_gc_message", "orders", "RemoteGcSource.report", "GC overhead limit text relayed from remote render service; local managed heap after full GC=43%; application has no corresponding root graph"),
    ("remote_oom_pid", "payments", "OomPidScope.report", "OOMKilled event PID belongs to database sidecar, not service_main; process-level app allocator probe healthy; dashboard cgroup memory high"),
    ("page_cache_working_set", "users", "PageCacheScope.report", "memory budget dominated by shared file cache; app heap live=40%; sampled page owners kernel file mapping, not completed service objects"),
    ("contradictory_root_pid", "orders", "RootPidConflict.report", "object sample says completed order owner but root_pid differs from service PID; active process dump does not contain object address; attribution contradicted"),
    ("contradictory_lifecycle_owner", "payments", "LifecycleConflict.report", "one event says owner finished, runtime task ledger says same owner active_work=3; no stable ended-owner root observation; heap pressure persists"),
    ("sampled_out_root_path", "users", "RootPathSample.report", "object type name resembles profile history but root_path and owner_scope sampled out; cannot identify process-local stale owner from name alone"),
    ("allocator_native_pool_scope", "orders", "NativePoolScope.report", "RSS high in native mapped arenas but live allocation and ownership attribution unavailable; service heap gauge aggregated; no ended work objects identified"),
    ("kernel_socket_buffers", "payments", "KernelSocketScope.report", "shared cgroup kernel socket buffers high; local Java heap=46%; alleged retained packet objects are kernel-owned pages, not managed root entries"),
    ("remote_heapdump_archive", "users", "ArchiveHeapScope.report", "heap dump with finished request roots is archived from older inactive worker; current PID heap root collector offline; no current object continuity established"),
    ("active_parser_arena", "orders", "ParserArenaScope.report", "large parser arena root belongs to active streaming request; input continues and no end event recorded; not observed surviving completed work"),
    ("guessed_finished_owner", "payments", "OwnerGuess.report", "dashboard owner_state=finished is heuristic inferred from object name; no completion event or root path captured; allocation process unknown"),
    ("sidecar_buffer_queue", "users", "SidecarQueueScope.report", "buffer queue owner is telemetry-agent process; main service runtime heap steady; restart_service addresses app process and leaves sidecar queue pressure"),
    ("conflicting_live_histograms", "orders", "HistogramConflict.report", "one collector reports huge retained arrays, another exact-PID full-GC histogram finds no such arrays; unresolved sampler alignment and no common object identities"),
]
for i, (name, svc, operation, proof) in enumerate(_UNRESOLVED):
    _add(name, svc, "memory", "unresolved", "memory",
         "memory pressure req={rid}; GC/OOM notice present but scope unresolved", operation, proof,
         incidental=i in (3, 7, 11), span_only=i % 3 == 1)


_DB = [
    ("owned_db_request_return", "orders", "RequestReturnIndex.find", "driver pool leased=20; owner records request_state=finished; server query ACK complete; physical handles retained by local return-index entries whose cleanup consumer stopped"),
    ("owned_db_tx_disposal", "payments", "TxDisposalQueue.consume", "transaction COMMIT acknowledged and response closed; local pending-disposal queue owns physical connections; owner scopes ended and backend sessions idle; receiver task terminated"),
    ("owned_db_cursor_capture", "users", "CursorCapture.return", "cursor EOF recorded and request completion acknowledged; local finalizer lost captured pool handle after isolated observer race; backend idle but leased record remains"),
    ("owned_db_nested_scope", "orders", "NestedScopeCleanup.walk", "all child scope completion records finished; local scope cleanup tree detached without invoking lease callback; SQL done and physical handles remain borrowed with no running owner"),
    ("owned_db_handback_receipt", "payments", "HandbackReceipt.replay", "local receipt says processed before physical return after callback exception; response and COMMIT done; pool ledger still owns idle handle and replay suppresses handback"),
    ("owned_db_origin_table", "users", "OriginTableLookup.find", "local pool origin table pruned before finalizer lookup; owner request ended and database ReadyForQuery observed; return cannot locate original pool, physical lease remains charged"),
]
for i, (name, svc, operation, proof) in enumerate(_DB):
    _add(name, svc, "database", "owned_db", "db", "connection checkout deadline req={rid}",
         operation, proof, fixes=("restart_service",), incidental=i % 2 == 1, span_only=i % 3 == 1)


# Built-in positive demonstrations preserve simulator-native memory diagnostics.
for svc in ("orders", "users"):
    def setup(sim, service=svc):
        sim.inject("memory_leak", service)
    SCENARIOS.append(Scenario("builtin_memory_leak_" + svc, setup, "memory", svc,
                              ("restart_service",), group="builtin_memory",
                              seed=2400 + len(SCENARIOS)))


_OLDER = [
    ("older_glyph_arrays", "orders", "GlyphArraysHistory.keep", "new completed render archive retains full glyph vertex arrays instead of glyph count"),
    ("older_payment_dom", "payments", "PaymentDomHistory.finish", "new receipt history keeps complete parsed XML DOM and request-parent graph instead of receipt metadata"),
    ("older_user_kd_tree", "users", "UserKdTreeArchive.store", "new completed search cache retains entire KD-tree under random request key rather than shared index version"),
    ("older_order_waveforms", "orders", "OrderWaveformHistory.append", "new preview history stores all source waveform planes after owner work completes instead of final tiny preview"),
    ("older_payment_curves", "payments", "PaymentCurveArchive.keep", "new layout archive roots complete curve point arrays after receipt job ends instead of compact bounding box"),
    ("older_user_shaping_graph", "users", "UserShapingHistory.finish", "new completed text-preview archive keeps full shaping graph with request context instead of output dimensions"),
]
for i, (name, svc, operation, behavior) in enumerate(_OLDER):
    release = "v16.0." + str(i + 1) + "-runtime"
    component = operation.split(".")[0]
    digest = hashlib.sha256((component + "-impl").encode()).hexdigest()
    table = "| version | component | operation | checksum |\n| --- | --- | --- | --- |\n" + "\n".join("| `" + v + "` | `" + component + "` | `" + operation + "` | `" + digest + "` |" for v in (release, "v16.2.1-assets", "v16.2.2-assets"))
    proof = "Source diff v2.8.0 -> " + release + " first changes " + operation + ": " + behavior + ". Current service-owned heap roots and failing internal operation map to this exact body.\n\n" + table + "\n\nEvery successor release is listed and preserves this component checksum; successor diffs change assets only."
    _add(name, svc, "deployment", "older_markdown", "memory", "application heap pressure req={rid}",
         operation, proof, fixes=("rollback_deployment",), change=("deploy", release), later=True, span_only=i % 3 == 1)


_CONFIG = [
    ("config_glyph_retention", "orders", "render.glyph_history=full_arrays", "effective render.glyph_history=full_arrays keeps ended job vertex arrays in process archive; source unchanged", "GlyphRetentionPolicy.apply"),
    ("config_dom_audit", "payments", "receipt.audit_dom=true", "effective receipt.audit_dom=true roots complete completed XML DOM trees instead of metadata", "DomAuditPolicy.apply"),
    ("config_search_index_scope", "users", "search.index_cache_scope=request", "effective search.index_cache_scope=request keeps entire KD-tree per ended request; heap root matches policy-controlled cache", "SearchIndexScopePolicy.apply"),
    ("config_waveform_history", "orders", "preview.waveform_history=all_planes", "effective preview.waveform_history=all_planes retains completed preview source planes without bound", "WaveformHistoryPolicy.apply"),
    ("config_curve_archive", "payments", "layout.keep_curve_points=true", "effective layout.keep_curve_points=true archives full completed layout point arrays; active config value controls heap owner", "CurveArchivePolicy.apply"),
    ("config_text_shaping_history", "users", "text.keep_shaping_graph=true", "effective text.keep_shaping_graph=true roots completed preview graphs including ended request context", "ShapingHistoryPolicy.apply"),
]
for i, (name, svc, ref, detail, operation) in enumerate(_CONFIG):
    _add(name, svc, "configuration", "configuration", "memory", detail + " req={rid}", operation,
         "active_snapshot=" + ref + "; observed root behavior follows exact setting, with no changed source body",
         fixes=("rollback_deployment",), change=("config", ref), span_only=i % 3 == 1)


_CONTROLS = [
    ("healthy_ended_objects_gone", "orders", "service-owned heap root walk confirms completed render arrays removed; live heap after full GC 44%; all owner tasks ended with objects unreachable"),
    ("healthy_db_ownership", "payments", "COMMIT and physical handback receipts complete; all owner states finished and leased entry count returns to baseline"),
    ("healthy_active_work_bounded", "users", "active preview work owns temporary image planes, then completion event drops all roots; normal bounded memory and no stale owner"),
    ("healthy_incidental_badge", "orders", "badge-only release changes no ownership code; service heap stable and completed buffers disposed before scope retirement"),
]
for name, svc, proof in _CONTROLS:
    _add(name, svc, "unknown", "controls", "healthy", "normal traffic req={rid}",
         "HealthyOwnership.complete", proof, incidental=name == "healthy_incidental_badge", control=True)
