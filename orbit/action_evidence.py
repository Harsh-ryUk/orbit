"""Causal evidence required by a remediation; independent of model confidence.

These checks restrict proposals. Authorization and telemetry recovery remain the
responsibility of the existing policy engine and verifier.
"""
import json
import re

from .heap_evidence import heap_restart_block
from .release_telemetry import attributed_origins, inline_text, inventory_entries


def local_logs(logs, service):
    return [g.get("sample", g["template"]) for g in logs if g["service"] == service]


def deployment_reference(changes, logs, service):
    """A new diagnostic or explicit 'since build/version X' reference to this deployment."""
    for change in changes:
        if change["service"] != service or change["kind"] != "deploy":
            continue
        pattern = r"\bsince\s+(?:build|version|deploy(?:ment)?)\s+" + re.escape(change["ref"]) + r"(?![\w.-])"
        for group in logs:
            if group["service"] != service:
                continue
            text = group.get("sample", group["template"])
            if re.search(pattern, text, re.I):
                return text
            version = r"\b(?:build|version)\s+" + re.escape(change["ref"]) + r"(?![\w.-])"
            if group.get("is_new") and re.search(version, text, re.I):
                return text  # a new diagnostic cites this version; an old/incidental tag is insufficient
            # Version-qualified diagnostics may lead with the release rather
            # than "build". Require both the exact version and a change symptom.
            ref = re.escape(change["ref"])
            if (group.get("is_new") and re.fullmatch(r"v\d+(?:\.\d+)+", change["ref"], re.I)
                    and re.search(r"(?<![\w.-])" + ref + r"(?![\w.-])", text, re.I)
                    and re.search(r"\b(?:new|regression|wrapper|no longer|introduced|since)\b", text, re.I)):
                return text
    return None


def checkout_span(span):
    """Classify the acquisition phase, excluding query, connect and transaction work."""
    name = re.sub(r"([a-z])([A-Z])", r"\1_\2", span["name"]).lower()
    if name == "db.pool.acquire":
        return True
    words = re.findall(r"[a-z0-9]+", name)
    if words and words[-1] == "async":
        words.pop()
    if not words or {"query", "statement", "lock", "mutex", "cursor", "execute"} & set(words):
        return False
    database = span.get("kind") == "db" or any(
        w in {"db", "sql", "jdbc", "odbc", "datasource", "sqlalchemy", "hikari", "hikaripool", "pgxpool", "psycopg"}
        for w in words)
    if not database:
        return False
    # Match terminal method names so a query inside a checkout namespace
    # cannot masquerade as acquisition. Split both dotted and camel-case APIs.
    tail = "".join(words[-2:])
    if "".join(words[-3:]) == "checkoutpooledconnection":
        return True
    # A pool's connect/get method leases an existing handle. The same
    # method on a physical connection may be opening a database socket.
    pool_api = any(w.endswith(("pool", "datasource")) for w in words[:-1])
    if words[-3:] in (["check", "out", "started"], ["check", "out", "failed"]):
        return True
    if pool_api and tail == "openconnection":
        return "pool" in (span.get("sample") or "").lower()
    if pool_api and words[-1] in {"get", "connect", "hold", "take", "open", "getconnection"}:
        return True
    if span.get("kind") == "db" and words[-1] in {"conn", "sessionget"}:
        return bool(re.search(r"pool|acquir|checkout|borrow", span.get("sample") or "", re.I))
    return (words[-1] in {"checkout", "borrow", "acquire", "rent", "reserve", "getconn"}
            or tail in {"getconnection", "acquireconnection", "borrowconnection", "rentconnection",
                              "checkoutconnection", "checkoutpooledconnection", "checkouthandle", "checkoutwait", "borrowobject", "getsession", "leaseconnection", "sessionget", "dbconn", "checkoutsocket", "poolwait", "allocatorwait", "poolget"})


def deployment_operations(traces):
    """Runtime resource/control events alone are not evidence of new application code."""
    resource_errors = {e["name"] for e in traces["error_spans"]
                       if checkout_span(e) or (e.get("kind") == "db" and _REMOTE_DATABASE_FAILURE.search(e.get("sample") or ""))}
    return [name for name in traces["new_ops"] if name not in resource_errors
            and not name.lower().startswith(("gc.", "container.", "retry."))]


_RELEASE_REGRESSION = re.compile(
    r"\b(?:introduced|first added|newly|regression|changed|changes|dropped|moved|omits?|removed|added|"
    r"retains?|copies|bypasses)\b", re.I)
_RELEASE_ARTIFACT = re.compile(r"\b(?:artifact|build|release|revision|version|deploy(?:ment)?)\b", re.I)
_RELEASE_COMPARISON = re.compile(
    r"\b(?:previous|prior|preceding|earlier|pre-change|pre-release)\s+"
    r"(?:build|release|version|artifact|revision|code|deployment)\b|"
    r"\b(?:introduced|added|changed)\s+(?:in|by|with)\s+(?:this|the new|the current)\s+"
    r"(?:build|release|version|artifact|revision|deployment)\b", re.I)


def deployment_cause(changes, logs, service, traces):
    """Require causal evidence for the same deployment the rollback would undo."""
    releases = [c for c in changes if c["service"] == service and c["kind"] == "deploy" and not c.get("rolled_back")]
    if not releases:
        return None
    current = releases[-1]
    if current.get("delta_s", 0) < 0:
        return None
    cited = deployment_reference([current], logs, service)
    if cited or not traces or traces.get("service") != service or len(releases) != 1:
        return cited

    local_errors = [e for e in traces["error_spans"] if e.get("service") == service]
    diagnostics = local_logs(logs, service) + [e.get("sample") or "" for e in local_errors]
    if not (any(_REMOTE_DATABASE_FAILURE.search(msg) or leak_diagnostic(msg) for msg in diagnostics)
            or any(e.get("evidence", {}).get("kind") == "db.retention" for e in local_errors)):
        for checkout in traces.get("release_checkouts", ()):
            if checkout["release"] == current["ref"] and checkout["count"] >= 2:
                return (f"release {checkout['release']} path {checkout['operation']} held most local pool capacity "
                        f"during {checkout['count']} observed checkout timeouts")

    added = deployment_operations(traces)
    if not added:
        return None
    messages = [g.get("sample", g["template"]) for g in logs
                if g["service"] == service and g.get("is_new")]
    # A fresh failure diagnostic naming a newly observed operation connects
    # the failure to the changed path. Trace novelty by itself is ambiguous.
    for name in added:
        if "." not in name or lifecycle_span({"name": name, "kind": "internal"}):
            continue
        for message in messages:
            if (_REMOTE_DATABASE_FAILURE.search(message) or leak_diagnostic(message)):
                continue
            if re.search(r"(?<![\w.])" + re.escape(name) + r"(?![\w.])", message, re.I):
                return message

    # Where no version is printed, require a diagnostic describing a change
    # from a prior release and a matching local application failure.
    app_errors = [e for e in traces["error_spans"]
                  if e.get("kind") == "internal" and e.get("service", service) == service
                  and e["name"] in added and not _REMOTE_DATABASE_FAILURE.search(e.get("sample") or "")]
    for message in messages:
        if app_errors and _RELEASE_COMPARISON.search(message):
            return message
        if not _RELEASE_REGRESSION.search(message):
            continue
        for error in app_errors:
            sample = error.get("sample") or ""
            # Corroboration for a named build artifact without an exact
            # version tag. Both signals must identify a release and the
            # component observed in the failed operation.
            component = error["name"].split(".", 1)[0]
            if (len(component) >= 4 and _RELEASE_ARTIFACT.search(sample)
                    and re.search(r"(?<![\w.])" + re.escape(component) + r"(?!\w)", message, re.I)):
                return message
            if (_RELEASE_ARTIFACT.search(sample) and _RELEASE_ARTIFACT.search(message)
                    and re.search(r"\bartifact\b", sample + " " + message, re.I)):
                return message
    return None


_CAUSAL_CHANGE = re.compile(
    r"\b(?:diff|introduc\w+|added|adds|changed|changes|first (?:moved|installed|enabled|added)|"
    r"removes?|removed|dropped|bypasses|omits?|swaps?|regression|began (?:at|with)|starts? with)\b", re.I)
_INCIDENTAL_REFERENCE = re.compile(
    r"\b(?:running|reporting|tagged|unrelated|unaffected|comparison only|ruled out|"
    r"did not (?:change|cause|introduce)|no regression)\b|"
    r"\b(?:only|solely)\s+(?:docs?|assets?|labels?|metadata|annotations?|static|logging|instrumentation)\b|"
    r"\b(?:docs?|assets?|labels?|metadata|annotations?|static|logging|instrumentation)\s+(?:only|exclusively)\b",
    re.I)
_CONTINUITY = re.compile(
    r"\b(?:unchanged|identical|same|preserv\w+|still (?:uses?|runs?|contains?)|"
    r"remains? (?:active|present)|carries|carried|retains?|keeps?)\b", re.I)
_COMPONENT = re.compile(
    r"\b(?:code|module|path|hash|fingerprint|sequence|ordering|wrapper|handler|"
    r"routine|implementation|regression|defect|behaviou?r|logic|callback|stack|function|protocol|checksum|builder|"
    r"field|digest|graph|schema|state machine|compiled default|symbol|exporter|operator|codec|binary|source body|object code)\b", re.I)
_NEWER_RELEASES = re.compile(
    r"\b(?:newer|later|subsequent|latest|current)\b[^;.!?]{0,55}"
    r"\b(?:releases?|builds?|artifacts?|deploys?|versions?|assets?|manifests?|packages?|rollouts?)\b", re.I)


def _mentions_ref(text, ref):
    return re.search(r"(?<![\w.-])" + re.escape(ref) + r"(?![\w.-])", text, re.I)


_CAUSAL_RELEASE_FIELD = re.compile(
    r"\b(?:causal(?:_diff)?_(?:artifact|build|release|version)|first_bad_(?:artifact|build|release|version)"
    r"|introduced_in|regressed_in)\s*[=:]\s*([\w.-]+)\b", re.I)
_CURRENT_RELEASE_FIELD = re.compile(
    r"\b(?:running|deployed|active|current)_(?:artifact|build|release|version)\s*[=:]\s*([\w.-]+)\b", re.I)
_BEHAVIOR_CHANGE = re.compile(
    r"\b(?:introduc\w+|add\w*|chang\w+|remov\w+|replac\w+|switch\w+|omit\w*|no longer|"
    r"now|first|instead|previous|prior|earlier|unchanged)\b", re.I)


def _component_in(text, name):
    component = name.split(".", 1)[0]
    return len(component) >= 4 and re.search(r"(?<![\w.])" + re.escape(component) + r"(?!\w)", text, re.I)


def _attributed_release(release, latest, clauses, application_errors, slow_ops):
    for clause in clauses:
        if (_mentions_ref(clause, release["ref"]) and _CAUSAL_CHANGE.search(clause)
                and not _INCIDENTAL_REFERENCE.search(clause)):
            return True
    message = "; ".join(clauses)
    causal = _CAUSAL_RELEASE_FIELD.findall(message)
    operations = set(application_errors) | set(slow_ops)
    corroborated = any(_component_in(message, name) for name in operations)
    if causal:
        return release["ref"] in causal and corroborated
    # A contextual running-version field is useful only alongside a
    # behavioral comparison and a matching new local application operation.
    if release is latest and release["ref"] in _CURRENT_RELEASE_FIELD.findall(message) and corroborated:
        return bool(_RELEASE_COMPARISON.search(message) and _BEHAVIOR_CHANGE.search(message))
    return False


_INTRODUCTION_VERB = re.compile(
    r"\b(?:introduc\w+|reus\w+|mov\w+|switch\w+|stor\w+|chang\w+|add\w+|"
    r"remov\w+|omit\w+|replac\w+|inlin\w+|rewr\w+|lost|dropped|left|"
    r"first (?:failed|appeared|changed|removed|replaced|introduced|added))\b", re.I)
_HISTORICAL_FIELD = re.compile(
    r"\b(?:regression[._](?:first|causal|introduced_in)[._]?(?:release|build|artifact|version)?|"
    r"first[._](?:bad|faulty|failing)[._](?:release|build|artifact|version)|"
    r"(?:behavior|behaviour|compiled_default|component)_changed_in|first_behavior_change|introduced_by_(?:artifact|build|release))"
    r"\s*[=:]\s*([\w.-]+)\b", re.I)
_UNCERTAIN_CONTINUITY = re.compile(
    r"\b(?:no longer|not (?:the same|identical|unchanged|preserved|confirmed)|may|might|possibly|"
    r"unconfirmed|unknown|unverified|suspect(?:ed)?|unrelated|comparison only|different|"
    r"not measured|(?:metadata|docs?|labels?|icons?|asset) (?:hash|digest|checksum))\b", re.I)
_REPLACEMENT = re.compile(
    r"\b(?:fixed|replaced|removed|disabled|rewritten|corrected|reverted|"
    r"hash mismatches?|(?:hash|digest|fingerprint) (?:changed|differs?))\b", re.I)


def _release_change_fields(ref, operation, message):
    """Tie an explicit deployment diff record to the observed operation."""
    kind = set(re.findall(r"\bchange[._]kind\s*[=:]\s*([\w.-]+)", message, re.I))
    versions = set(re.findall(r"\bchange[._](?:release|artifact|version)\s*[=:]\s*([\w.-]+)", message, re.I))
    operations = set(re.findall(r"\b(?:source[._])?changed[._](?:operation|symbol|span)\s*[=:]\s*([\w.:-]+)", message, re.I))
    return (kind == {"deploy"} and versions == {ref} and operations == {operation}
            and not _INCIDENTAL_REFERENCE.search(message) and not _UNCERTAIN_CONTINUITY.search(message))


def _historical_origin(ref, message, operation=None, *, from_span=False, predecessor=None):
    """A causal marker is distinct from a component provenance or build tag."""
    if operation is None:
        return False
    other_origins = attributed_origins(message)
    message = inline_text(message)
    if _release_change_fields(ref, operation, message):
        return True
    tagged = set(_CAUSAL_RELEASE_FIELD.findall(message) + _HISTORICAL_FIELD.findall(message))
    if len(tagged | other_origins) > 1:
        return False
    if ref in tagged or (ref in other_origins and (from_span or _component_in(message, operation))):
        return True
    # Provenance on its own is contextual. An explicit changed symbol
    # paired with the origin artifact identifies a component-level diff.
    origin = re.findall(r"\borigin[._](?:artifact|build|release|version)\s*[=:]\s*([\w.-]+)\b", message, re.I)
    changed = re.findall(r"\bchanged[._](?:symbol|span|operation|component)\s*[=:]\s*([\w.:-]+)", message, re.I)
    if ref in origin and any(symbol.casefold() == operation.casefold() for symbol in changed):
        return True
    version = re.escape(ref) + r"(?![\w.-])"
    for clause in re.split(r"[;\n]|(?<=[.!?])\s+", message):
        clause = re.sub(r"^\s*(?:(?:>\s*)+|#{1,6}\s+|[-*]\s+)", "", clause)
        if not _mentions_ref(clause, ref) or _INCIDENTAL_REFERENCE.search(clause):
            continue
        if re.search(r"\b(?:query comment|source map|comparison tag|reference metadata|annotation)\b", clause, re.I):
            continue
        # Tie the change verb to the version, even when the rest of the
        # diagnostic names more than one release.
        subject = re.search(r"(?:^|:)\s*(?:(?:build|version|release|artifact)\s+)?"
                           + version + r"(?:\s*:\s*|\s+)", clause, re.I)
        if subject:
            predicate = clause[subject.end():]
            if _INTRODUCTION_VERB.match(predicate) or (
                (from_span or _component_in(message, operation)) and re.match(
                    r"first (?:executes? the altered path|runs? the changed code)|"
                    r"is the first (?:artifact|version|release|build) whose .{1,100} (?:defect|fails?|regressed)",
                    predicate, re.I)):
                return True
        if not _component_in(clause, operation):
            continue
        # Comparative reports can put the release after the observed failure
        # or in a version-diff heading instead of at the start of a sentence.
        if predecessor:
            before = re.escape(predecessor) + r"(?![\w.-])"
            comparison = re.search(
                r"\b(?:build[- ]diff|source diff|code diff|artifact diff|regression comparison|diff)\b"
                r"[^\w.]*?(?:comparison\s+)?" + before + r"\s*(?:->|→|⇒|to|\.\.)\s*"
                + version, clause, re.I)
            describes_change = re.search(
                r"\b(?:finds?|shows?|introduc\w+|chang\w+|breaks?|adds?|omits?|removes?|removal|"
                r"deleted|dropped|regressed|lost|replaces?|disables?|fault|defect|regression)\b",
                clause, re.I)
            if comparison and describes_change and not _UNCERTAIN_CONTINUITY.search(clause):
                return True
        first_bad = re.search(
            r"\b(?:first (?:fails?|failed|breaks?|broke|appears?|seen|reproduces?)|"
            r"(?:defect|regression|fault|failure) (?:began|first (?:appeared|reproduced)|was introduced)|"
            r"(?:diff|bisect) (?:locates|points to|isolates|identifies)|"
            r"defect first enters the source tree packaged as|"
            r"(?:first defective|first failing) (?:build|artifact|release|version))"
            r"\s*(?:(?:in|at|with|after|to)\s+)?(?:(?:build|version|release|artifact)\s+)?"
            + version, clause, re.I)
        if first_bad and not _UNCERTAIN_CONTINUITY.search(clause):
            return True
        introduced_at = re.search(
            r"\b(?:introduced|first changed|regressed|first broke|added|changed)\s+(?:in|at|by)\s+"
            r"(?:(?:build|version|release|artifact)\s+)?" + version, clause, re.I)
        operation_release = re.search(
            r"(?<![\w.])" + re.escape(operation) + r"\s+(?:from|in)\s+" + version + r"\s+", clause, re.I)
        if introduced_at or (operation_release and _INTRODUCTION_VERB.match(clause[operation_release.end():])):
            return True
    return False


_COMPONENT_DIGEST = re.compile(
    r"\b(?:component|source|code|symbol|module)[_. -]+(?:digest|sha(?:256)?|hash|checksum|fingerprint)"
    r"""["']?\s*(?:[:=]\s*|\s+)["']?([\w:-]+)""", re.I)


_DIGEST_VALUE = r"(?:sha256|digest|hash|checksum|fingerprint)"
_MANIFEST_PATH = re.compile(
    r"\bmanifest\[([^\]]+)\]\.components?\[([^\]]+)\]\."
    + _DIGEST_VALUE + r"\s*=\s*([\w:-]+)", re.I)
_NAMED_DIGEST = re.compile(
    r"\s*[:.,]?\s*(?:(?:module|component|symbol)\s*=\s*)?([\w.:-]+)\s+"
    + _DIGEST_VALUE + r"\s*(?:[:=]\s*|\s+)([\w:-]+)", re.I)


def _component_matches(component, operation):
    component = component.casefold()
    owner = operation.split(".", 1)[0].casefold()
    return component in {operation.casefold(), owner, owner + "component"}


def _json_manifest_entries(message):
    decoder = json.JSONDecoder()
    for start in re.finditer(r"\{", message):
        try:
            record, _ = decoder.raw_decode(message, start.start())
        except (ValueError, RecursionError):
            continue
        if not isinstance(record, dict) or not isinstance(record.get("components"), dict):
            continue
        refs = {record[key] for key in ("artifact", "release", "version", "image")
                if isinstance(record.get(key), str) and record[key]}
        if len(refs) != 1:
            continue
        ref, = refs
        for component, entries in record["components"].items():
            if isinstance(entries, str):
                yield ref, component, entries
            elif isinstance(entries, dict):
                for key in ("sha256", "digest", "hash", "checksum", "fingerprint"):
                    if isinstance(entries.get(key), str):
                        yield ref, component, entries[key]


def _digest_continuity(clauses, release, successors, operation, records=()):
    """Confirm the same component digest on every release in chronological order."""
    refs = [c["ref"] for c in [release, *successors]]
    markers = re.compile(
        r"(?<![\w.-])(?:" + "|".join(re.escape(ref) for ref in sorted(refs, key=len, reverse=True))
        + r")(?![\w.-])", re.I)
    values = {ref.casefold(): set() for ref in refs}
    # Keep each record separate, including raw Markdown cells with embedded
    # punctuation. A header from one diagnostic never supplies another.
    for record in records:
        for ref, component, digest in inventory_entries(record):
            if ref.casefold() in values and _component_matches(component, operation):
                values[ref.casefold()].add(digest)
    for clause in clauses:
        entries = list(_MANIFEST_PATH.findall(clause))
        if "{" in clause:
            entries.extend(_json_manifest_entries(clause))
        for ref, component, digest in entries:
            if ref.casefold() in values and _component_matches(component, operation):
                values[ref.casefold()].add(digest)

        releases = list(markers.finditer(clause))
        for i, entry in enumerate(releases):
            end = releases[i + 1].start() if i + 1 < len(releases) else len(clause)
            remainder = clause[entry.end():end]
            # Values belong to the immediately preceding release and, when
            # named, to the operation's component rather than the image.
            field = _COMPONENT_DIGEST.match(remainder.lstrip(" \t,:\"'[{("))
            if field:
                values[entry[0].casefold()].add(field[1])
                continue
            named = _NAMED_DIGEST.match(remainder)
            if named and _component_matches(named[1], operation):
                values[entry[0].casefold()].add(named[2])
                continue
            # A compact inventory can use slash or colon separators. The
            # actor and digest must be separate fields directly after the release.
            row = re.match(r"([/:])([\w.-]+)\1([a-zA-Z0-9_-]{3,})(?![\w.-])", remainder)
            if row and _component_matches(row[2], operation):
                values[entry[0].casefold()].add(row[3])
    if not any(values.values()):
        return None
    if any(len(digests) != 1 for digests in values.values()):
        return False
    digests = set.union(*values.values())
    return len(digests) == 1 and bool(re.fullmatch(r"[\w:-]{3,}", next(iter(digests)))) and not any(
        digest.casefold() in {"unknown", "missing", "none", "null", "not_collected", "unavailable", "unverified"} for digest in digests
    )


def _continued_regression(records, release, successors, operation):
    clauses = [part for record in records for part in re.split(r";|(?<=[.!?])\s+", record)]
    def relevant(clause):
        symbols = re.findall(r"\b(?:changed_symbol|component|symbol|operation|span)\s*[=:]\s*([\w.:-]+)", clause, re.I)
        return not symbols or any(_component_in(symbol, operation) for symbol in symbols)

    compatible = [c for c in clauses if _CONTINUITY.search(c) and _COMPONENT.search(c)
                  and not _UNCERTAIN_CONTINUITY.search(c) and relevant(c)]
    for clause in clauses:
        later = _NEWER_RELEASES.search(clause) or any(_mentions_ref(clause, c["ref"]) for c in successors)
        if later and _COMPONENT.search(clause) and _REPLACEMENT.search(clause):
            return False
    manifests = [c for c in clauses if relevant(c) and not _UNCERTAIN_CONTINUITY.search(c)]
    digest_proof = _digest_continuity(manifests, release, successors, operation, records)
    if digest_proof is not None:
        return digest_proof
    named = {c["ref"] for c in successors if any(_mentions_ref(part, c["ref"]) for part in compatible)}
    if len(named) == len(successors):
        return True
    for clause in compatible:
        later = _NEWER_RELEASES.search(clause)
        if not later:
            continue
        if len(successors) > 1 and not re.search(r"\b(?:newer|later|subsequent)\b", later[0], re.I):
            continue
        if len(successors) == 1 or re.search(
            r"\b(?:releases|builds|artifacts|deploys|versions|manifests|packages|rollouts)\b", later[0], re.I
        ):
            return True
    return False


def _historical_deployment(releases, messages, application_errors, slow_ops):
    span_messages = {name: e["sample"] for name, e in application_errors.items() if e.get("sample")}
    reported = []
    supported = []
    for i, release in enumerate(releases[:-1]):
        if release.get("delta_s", 0) < 0:
            continue
        successors = releases[i + 1:]
        operations = set(application_errors) | slow_ops
        for operation in sorted(operations):
            span_message = span_messages.get(operation)
            related = [m for m in messages if _component_in(inline_text(m), operation) or (
                len(operations) == 1 and span_message and _historical_origin(
                    release["ref"], m, operation, predecessor=release.get("previous")))]
            records = [*related, *([span_message] if span_message else [])]
            proof = next((m for m in related if _historical_origin(
                release["ref"], m, operation, predecessor=release.get("previous"))), None)
            if not proof and span_message and _historical_origin(
                release["ref"], span_message, operation, from_span=True, predecessor=release.get("previous")
            ):
                proof = span_message
            if not proof:
                continue
            reported.append((release, proof))
            if _continued_regression(records, release, successors, operation):
                supported.append((release, "; ".join(records)))
            break
    return reported, supported


def _deployment_assessment(changes, logs, service, traces):
    releases = [c for c in changes if c["service"] == service and c["kind"] == "deploy" and not c.get("rolled_back")]
    if not releases:
        return None, None, None
    latest = releases[-1]
    added = set(deployment_operations(traces)) if traces and traces.get("service") == service else set()
    app_errors = {e["name"]: e for e in traces["error_spans"]
                  if e["name"] in added and e.get("service", service) == service and e.get("kind") == "internal"} if added else {}
    slow_ops = set(traces.get("slow_new_internal", ())) & added if added else set()
    for name, sample in (traces.get("slow_failure_samples", {}) if traces and added else {}).items():
        if name in slow_ops:
            app_errors.setdefault(name, {"sample": sample})
    messages = [g.get("sample", g["template"]) for g in logs if g["service"] == service and g.get("is_new")]
    reported, supported = _historical_deployment(releases, messages, app_errors, slow_ops)

    # Preserve current-release attribution, while treating a separate
    # historical claim and a current claim as conflicting evidence.
    current = deployment_cause(changes, logs, service, traces)
    if latest.get("delta_s", 0) >= 0 and (app_errors or slow_ops):
        # The failing application span can carry an exact causal attribution
        # when the log only has a contextual running-version label.
        for operation, error in app_errors.items():
            sample = error.get("sample") or ""
            if sample and _historical_origin(latest["ref"], sample, operation, from_span=True,
                                             predecessor=latest.get("previous")):
                current = sample
                break
        for message in messages:
            clauses = re.split(r";|(?<=[.!?])\s+", message)
            if _attributed_release(latest, latest, clauses, app_errors, slow_ops):
                if app_errors or any(_component_in(message, name) for name in slow_ops):
                    current = message
                    break
    if reported:
        if len(reported) == len(supported) == 1 and not current:
            release, evidence = supported[0]
            return release, evidence, None
        return None, None, reported[0][1]
    return (latest, current, None) if current else (None, None, None)


def resolve_deployment(changes, logs, service, traces):
    """Return the causal release and the evidence that permits its rollback."""
    release, evidence, _ = _deployment_assessment(changes, logs, service, traces)
    return release, evidence


def deployment_diagnosis(changes, logs, service, traces):
    """Report an observed release regression even when rollback must wait for more evidence."""
    _, evidence, historical = _deployment_assessment(changes, logs, service, traces)
    return evidence or historical


def configured_limit(changes, logs, service, errors=(), *, qualified=False):
    """Match the changed knob/value with the actual limit cited by a local error."""
    aliases = {"timeout": ("timeout",), "pool_size": ("pool_size", "max"),
               "cache_ttl": ("cache_ttl", "ttl"), "mem_limit": ("mem_limit",)}

    def value(text):
        match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(ms|s)?", text.lower())
        return float(match[1]) / (1000 if match[2] == "ms" else 1) if match else text.lower()

    texts = local_logs(logs, service) + [e["sample"] for e in errors if e.get("service", service) == service and e.get("sample")]
    for change in changes:
        if (change["service"] != service or change["kind"] != "config" or "=" not in change["ref"]
                or change.get("rolled_back") or change.get("delta_s", 0) < 0):
            continue
        knob, changed = change["ref"].lower().split("=", 1)
        if not qualified and not re.fullmatch(r"[a-z_]+", knob):
            continue
        for text in texts:
            # 'max' is a pool-size alias only in pool-related diagnostics.
            for key, observed in re.findall(
                r"""(?<![\w.-])([a-z_][\w.-]*)\s*=\s*["']?([\w.:%/-]+)""", inline_text(text).lower()
            ):
                if (key in aliases.get(knob, (knob,)) and (key != "max" or "pool" in text.lower())
                        and value(observed.rstrip(".")) == value(changed)):
                    return text
    return None


_CONFIG_EFFECT = re.compile(
    r"\b(?:caus\w+|forces?|keeps?|pins?|roots?|retains?|leaves?|holds?|"
    r"grows? with|grows? after|follows?|drives?|"
    r"enables?|disables?|prevents?|drops?|skips?|removes?|exceeds?)\b", re.I)
_CONFIG_CONTEXT = re.compile(
    r"\b(?:unrelated|background|context only|comparison only|unconfirmed|"
    r"did not (?:cause|change|affect)|no effect|ruled out|pre-existing|predates (?:the )?change)\b", re.I)


def configuration_restart_conflict(changes, logs, service, traces):
    """Corroborate a persistent change before blocking a heap restart."""
    latest = next((c for c in reversed(changes) if c["service"] == service and c["kind"] == "config"
                   and not c.get("rolled_back")), None)
    if not latest:
        return None

    def causal(text):
        return text and _CONFIG_EFFECT.search(text) and not _CONFIG_CONTEXT.search(text)

    recent = [group for group in logs if group["service"] == service and group.get("is_new")
              and causal(group.get("sample", group["template"]))]
    errors = []
    if traces and traces.get("service") == service:
        errors = [span for span in traces["error_spans"] if span.get("service") == service and causal(span.get("sample"))]
        represented = {span["name"] for span in errors}
        errors.extend(dict(service=service, sample=sample) for name, sample in traces.get("slow_failure_samples", {}).items()
                      if name not in represented and causal(sample))
    return configured_limit([latest], recent, service, errors, qualified=True)


def memory_restart_conflict(changes, logs, service, traces):
    evidence = configuration_restart_conflict(changes, logs, service, traces)
    if evidence:
        return "an active configuration setting explains the memory growth", evidence
    evidence = deployment_diagnosis(changes, logs, service, traces)
    if evidence:
        return "release evidence explains the memory growth", evidence
    return None, None


# A local leak has a lifecycle symptom: a borrower finished but the client
# still owns its slot. Queue depth or a checkout timeout alone can be caused
# by a slow/unreachable database and is insufficient.
_POOL_RESOURCE = re.compile(r"\b(?:pool|checkout|checked_out|borrower|lease|session|connection|handle|transaction|cursor|permit|slot|client|rows)s?\b", re.I)
_LEAK_COUNT = re.compile(r"\b(?:orphaned|leaked|unreturned|unreleased)(?:[ _](?:connections|leases|handles|sessions))?\s*[=:]\s*(\d+)\b", re.I)
_UNCERTAIN = re.compile(r"\b(?:possible|potential|suspected|maybe|no evidence|no leak|not detected|false alarm|ruled out|no longer)\b|"
                        r"\b(?:no|zero|0|not|without)\s+(?:orphaned|abandoned|leaked|unreturned|unreleased|connection leak)", re.I)
_LOST_OWNERSHIP = re.compile(
    r"\b(?:orphaned|abandoned|leaked|unreturned|unreleased) (?:client )?(?:connections?|leases?|sessions?|handles?|owners?|slots?)\b|"
    r"(?:connection|handle|lease|slot|session|permit)s? (?:was |were )?(?:not|never) (?:returned|released)|"
    r"connection leak detected|lost a release|stopped returning|retained closed|retains completed|whose requests ended|"
    r"(?:lease owner|transaction owner|borrower|owner (?:task|coroutine|thread))"
    r"(?: (?:was|has|already|task|is))*[ :=_]+(?:disappeared|completed|finished|terminated|missing|exited|gone)\b|"
    r"(?:cancelled|completed) [^;]{0,30}still owns|borrowed handles with terminated worker threads|"
    r"skipped release|permits held after tasks exited|held (?:by|after) (?:an? )?(?:exited|dead|terminated) (?:task|thread|worker)", re.I)
_REMOTE_DATABASE_FAILURE = re.compile(
    r"connection refused|connectionrefused|econnrefused|authentication failed|sqlstate|"
    r"read[ -]only|deadlock|lock wait|too many (?:clients|connections)|server unavailable|primary unavailable",
    re.I)


_TERMINAL_OWNER = re.compile(
    r"\b(?:completed|finished|retired|dead|terminated|exited|cancelled) (?:[\w-]+ ){0,2}"
    r"(?:requests?|handlers?|jobs?|threads?|workers?|tasks?|coroutines?|transactions?)\b|"
    r"\b(?:requests?|handlers?|jobs?|workers?|tasks?|coroutines?|borrowers?|owners?)"
    r"(?: (?:has|had|already))? (?:completed|finished|exited|returned|terminated)\b|"
    r"\b(?:owner|borrower)(?:_state|_status)?=(?:finished(?:_transaction)?|dead|terminated|exited|gone|missing)\b|"
    r"\b(?:borrower|owner)_alive=false\b", re.I)
_RETAINED_HANDLE = re.compile(
    r"\b(?:still (?:own(?:s)?|hold(?:s)?|checked[ -]out|leased|pinned)|remains? (?:leased|referenced|checked[ -]out)|"
    r"(?:never|without) (?:closed|closing|returning|releasing)|without calling [\w.]*release|"
    r"retain(?:s|ed)? (?:physical )?(?:handles|connections)|left open|live checkout|leases? still held)\b|"
    r"\b(?:returned|released)=false\b|\b(?:object_state=allocated|handle_state=checked_out|pinned_connection=true)\b",
    re.I)


_LOCAL_LIFECYCLE_END = re.compile(
    r"\b(?:closed|completed|finished|retired|dead|terminated|exited|cancelled|aborted|discarded)"
    r" (?:[\w-]+ ){0,3}(?:requests?|responses?|routes?|handlers?|jobs?|threads?|workers?|tasks?|fibers?|coroutines?|owners?)\b|"
    r"\b(?:request|response|handler|worker|task|fiber|owner|scope|iterator|stream|guard|context)"
    r"(?: (?:was|has|had|already|is|object|session))*[ =_:]+"
    r"(?:closed|completed|finished|returned|terminated|exited|deallocated|collected|aborted|orphaned|abandoned|dropped)\b|"
    r"request[- ]finished|response[- ]finished|ended request|completed response|request context finished|"
    r"after (?:its )?(?:callback exited|response was serialized|response already sent|session owner was collected)|"
    r"\b(?:owner|scope|borrower)(?:_state|_status)?=(?:finished|dead|terminated|exited|gone)\b",
    re.I)
_UNRETURNED_RESOURCE = re.compile(
    r"\b(?:still own|still hold|remains? checked out|remains? leased|never return|never closed|"
    r"not returned|not released|unclosed|leaked|lease outstanding|leases outstanding|"
    r"left (?:a )?(?:pooled )?connection|retains? (?:a )?connection|"
    r"connection remains checked out|connection remains borrowed|connection leaked|session handles remain|"
    r"retains? (?:session binding|poolconnection|pool guard|hdbc leases)|"
    r"(?:still own|still owns) (?:[\w]+ )?(?:connections|leases)|"
    r"pins? (?:a )?\w* ?connection|live \w*connection|retained_by=)\b|"
    r"\b(?:dispose|close|release|checkin|return|finalizer|cleanup|sessionrelease)"
    r"(?:[\w.]*| callback| calls)?[ =_:]+(?:skipped|omitted|bypassed|missing|false|0)\b|"
    r"\b(?:return_count|returns|close_calls)=0\b", re.I)


def _terminal_owner_holds_handle(message):
    ended = _TERMINAL_OWNER.search(message) or _LOCAL_LIFECYCLE_END.search(message)
    retained = _RETAINED_HANDLE.search(message) or _UNRETURNED_RESOURCE.search(message)
    return bool(ended and retained)


def leak_diagnostic(message):
    if not _POOL_RESOURCE.search(message.replace("_", " ")) or _UNCERTAIN.search(message):
        return False
    if re.search(r"\b(?:all (?:handles|connections|leases) (?:were )?returned|(?:returned|released)=true)\b", message, re.I):
        return False
    counts = _LEAK_COUNT.findall(message)
    if counts:
        return any(value.strip("0") for value in counts)
    # Some drivers expose ownership as inventory counters. Zero idle slots is
    # ambiguous. Outstanding client leases with zero owners is a contradiction.
    fields = {k.lower(): int(v) for k, v in re.findall(r"\b([a-zA-Z_]+)\s*=\s*([0-9]{1,12})(?![\w.])", message)}
    outstanding = any(fields.get(k, 0) > 0 for k in ("leased", "checked_out", "checkedout", "in_use", "borrowed"))
    ownerless = any(fields.get(k) == 0 for k in ("active_owners", "live_owners", "lease_owners", "borrower_count"))
    # Join the owner's terminal state to a still-allocated handle in the
    # same diagnostic. A checkout deadline on a live owner is ordinary load.
    if _terminal_owner_holds_handle(message):
        return True
    return bool(_LOST_OWNERSHIP.search(message)) or (outstanding and ownerless)


def lifecycle_span(span):
    name = re.sub(r"([a-z])([A-Z])", r"\1_\2", span["name"]).lower()
    return span.get("kind") == "internal" and bool(re.search(
        r"(?:close|dispose|dispos|release|return|cleanup|teardown|exit|finish|complete|finaliz|drop|checkin|passivat)", name))


def _local_pool_leak(service, anomalies, changes, logs, tr):
    if not tr or not any(a["metric"] == "db_pool" and a["service"] == service for a in anomalies):
        return False
    bn = tr["bottleneck"]
    if bn and (bn.get("service", service) != service or not checkout_span(bn)):
        return False
    errors = tr["error_spans"]
    stalled = bn and checkout_span(bn) and bn.get("delta", 0) >= .15 and bn.get("share", 0) >= .5
    if not any(checkout_span(e) for e in errors) and not stalled:
        return False
    samples = [e.get("sample") or "" for e in errors]
    recent = [g.get("sample", g["template"]) for g in logs if g["service"] == service and g.get("is_new")]
    structured = any(e.get("service") == service and checkout_span(e)
                     and e.get("evidence", {}).get("kind") == "db.retention" for e in errors)
    confirmed = structured or any(leak_diagnostic(msg) for msg in recent + samples)
    if not confirmed:
        return False
    for e in errors:
        if e.get("service", service) != service:
            return False
        # A failing local teardown/audit span can itself document the leak.
        cleanup = e.get("kind") == "internal" and (leak_diagnostic(e.get("sample") or "") or lifecycle_span(e))
        if not checkout_span(e) and not cleanup:
            return False
    checkout_names = {e["name"] for e in errors}
    if set(tr["new_ops"]) - checkout_names or tr.get("downstream_failures"):
        return False
    if any(c["service"] == service and c["kind"] == "config" for c in changes):
        return False
    if resolve_deployment(changes, logs, service, tr)[0]:
        return False
    return not any(_REMOTE_DATABASE_FAILURE.search(msg) for msg in local_logs(logs, service) + samples)


def action_supported(tool, category, service, anomalies, changes, logs, traces):
    """Return an explanation when observed evidence contradicts the tool's purpose."""
    texts = " ".join(local_logs(logs, service)).lower()
    tr = traces if traces and traces["service"] == service else None
    errors = tr["error_spans"] if tr else []
    bottleneck = tr["bottleneck"] if tr else None
    if tool == "rollback_deployment" and category == "deployment":
        if not resolve_deployment(changes, logs, service, tr)[0]:
            return "no diagnostic connects the fault to the deployment this action would undo"
    if tool == "restart_service" and category == "database":
        if not _local_pool_leak(service, anomalies, changes, logs, tr):
            return "restart requires local pool pressure, failed checkout and confirmed lost ownership without a competing cause"
    if tool == "restart_service" and category == "cache":
        redis_down = any(a["service"] == "redis" and a["metric"] == "redis_up" for a in anomalies)
        connection_failure = any(e["kind"] == "cache" and "connectionrefused" in (e.get("sample") or "").lower() for e in errors)
        if not redis_down and not connection_failure:
            return "a low cache-hit ratio alone does not establish a Redis outage"
    if tool == "restart_service" and category == "memory":
        reason, _ = memory_restart_conflict(changes, logs, service, tr)
        if reason:
            return reason
        unresolved = heap_restart_block(service, logs, tr)
        if unresolved:
            return unresolved
        heap = any(word in texts for word in ("heap", "outofmemory", "gc overhead"))
        if not heap and bottleneck and bottleneck["kind"] in ("cache", "db", "external") and bottleneck["share"] >= 0.6:
            return "trace latency points to another resource without corroborating heap-exhaustion evidence"
    return None
