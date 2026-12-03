"""Evidence that restarting a service can release its own retained memory."""
import re


_OBJECT = re.compile(
    r"\b(?:allocations?|objects?|buffers?|arrays?|graphs?|payloads?|[a-z0-9_]*cache|maps?|"
    r"queues?|rings?|rows?|planes?|tables?|images?|entries|arenas?|regions?|trees?|vectors?|"
    r"matrices|models?|pages?|chunks?|slices?|strings?|closures?|bytes|references?|rasters?|bitmaps?|"
    r"tensors?|meshes?|frames?|segments?|dictionaries|masks?)\b", re.I
)
_RETENTION = re.compile(
    r"\b(?:retains?|retained|holds?|still held|still linked|holds? onto|remain(?:s|ed)?|"
    r"rooted|persist(?:s|ed)?|not (?:freed|released|reclaimed)|never (?:frees?|expires?|released)|"
    r"pins?|pinned|references?|still (?:alive|referenced)|"
    r"leaked|keeps?|kept|backlog|surviv(?:e|es|ed)|not evicted|"
    r"roots? (?:identify|point(?:s)? to|resolve(?:s)? to)|root path belongs to)\b", re.I
)
_LIFECYCLE = re.compile(
    r"\b(?:completed|ended|finished|cancelled|canceled|closed|abandoned|retired|terminated|exited|idle)"
    r"(?: [\w-]+){0,3} (?:requests?|responses?|jobs?|tasks?|workers?|owners?|scopes?|frames?|sessions?|calls?)\b|"
    r"\b(?:task|worker|consumer|owner|request|response|job|scope|cleanup|eviction|reaper)"
    r"(?: [\w-]+){0,4} (?:ended|finished|closed|completed|exited|terminated|failed|stopped|lost wakeup|"
    r"no longer exist|vanished|gone)\b|"
    r"\b(?:completed|finished|stopped) (?:[\w-]+ ){0,2}(?:buffers?|rasters?|bitmaps?|arrays?|renders?|"
    r"graphs?|objects?|models?|planes?|tensors?|frames?|meshes?|segments?)\b|"
    r"\b(?:after (?:completion|response|request end|close|cancellation|disconnect)|"
    r"(?:live|active) (?:requests?|owners?)(?: count)?[ =:]*(?:0|zero)|no live owner|owner[_ .]state[=:](?:ended|completed|terminated))\b",
    re.I
)
_LOCAL = re.compile(
    r"\b(?:process[- ]local|in[- ]process|service[- ]local|application[- ]local|local|"
    r"heap (?:dominators?|roots?|profile|dump)|retained (?:heap|object graph)|managed heap|"
    r"worker (?:registry|cache|queue|map)|application (?:heap|registry|cache)|"
    r"process (?:[\w-]+ ){0,2}(?:registry|ring|cache|map|queue|history)|"
    r"rooted|retained by|dominat(?:es?|ed))\b", re.I
)
_UNCERTAIN = re.compile(
    r"\b(?:root (?:attribution|ownership) (?:unavailable|unknown|unresolved)|"
    r"(?:source mapping|retained[- ]object type|heap provenance|retained[- ]root attribution|"
    r"memory lifecycle|allocation ownership) (?:absent|unavailable|unknown|not (?:observed|resolved))|"
    r"no (?:retained[- ]root attribution|local (?:lifecycle|ownership) proof|"
    r"(?:heap|allocation) owner (?:identified|observed)|changed operation or controlling setting identified)|"
    r"live failing allocation not resolved|"
    r"(?:heap|retained[- ]root|owner) (?:samples?|snapshots?|profiles?) (?:disagree|conflict)|"
    r"unknown (?:native |heap )?allocation owner|"
    r"(?:root|ownership|allocation) (?:sampler|data|accounting) (?:offline|incomplete|missing|unavailable)|"
    r"only (?:high )?(?:heap|rss)(?: metric)? observed)\b", re.I
)
_UNRELIABLE = re.compile(
    r"\b(?:suspected|possible leak|hypothesis only|sampled out|hypothetical|unconfirmed|"
    r"could not attribute|cannot attribute|no (?:local |confirmed )?(?:leak|retention)|"
    r"owners? (?:active|live)|still serving|"
    r"(?:metadata|support) (?:archive|reference))\b", re.I
)
_OTHER_PRESSURE = re.compile(
    r"\b(?:sustained (?:input|incoming) pressure|incoming workload continually allocates|"
    r"(?:memory|rss) (?:dominated|accounted for|driven) by (?:page cache|shared|sidecar|other processes|traffic)|"
    r"(?:shared sidecar|kernel|filesystem) allocation|container budget consumed alongside shared)\b", re.I
)
_OWNER = re.compile(r"\bheap[._]retained_owner\s*=\s*([a-zA-Z_][\w.:-]+)\b", re.I)
_BYTES = re.compile(r"\bheap[._]retained_bytes\s*=\s*([1-9][0-9]*)(?![\w.])", re.I)
_ENDED = re.compile(r"\bheap[._]owner_state\s*=\s*(?:completed|ended|exited|terminated)\b", re.I)


def _owned_memory(text):
    if _UNCERTAIN.search(text) or _UNRELIABLE.search(text) or _OTHER_PRESSURE.search(text):
        return False
    owner = _OWNER.search(text)
    if owner and owner[1].lower() not in {"unknown", "none", "unavailable", "unresolved"}:
        if _BYTES.search(text) and _ENDED.search(text):
            return True
    return bool(_OBJECT.search(text) and _RETENTION.search(text) and _LIFECYCLE.search(text) and _LOCAL.search(text))


def heap_restart_block(service, logs, traces):
    """Require recent, affirmative ownership from this process and reject conflicting evidence."""
    recent = [g for g in logs if g["service"] == service and g.get("is_new")]
    messages = [g.get("sample", g["template"]) for g in recent]
    evidence = [g.get("evidence", {}) for g in recent]
    if traces and traces.get("service") == service:
        internal = [e for e in traces["error_spans"] if e.get("service") == service and e.get("kind") == "internal"]
        messages.extend(e["sample"] for e in internal if e.get("sample"))
        evidence.extend(e.get("evidence", {}) for e in internal)
        messages.extend(traces.get("slow_failure_samples", {}).values())
    if any(_UNCERTAIN.search(msg) or _OTHER_PRESSURE.search(msg) for msg in messages):
        return "heap ownership is unresolved or the pressure comes from outside the retained application state"
    if not any(fact.get("kind") == "heap.retention" for fact in evidence) and not any(_owned_memory(msg) for msg in messages):
        return "memory pressure lacks evidence of retained memory owned by an ended local workload"
    return None
