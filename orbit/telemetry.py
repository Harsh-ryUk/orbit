"""Canonical action evidence at the telemetry boundary.

Services come from the collector's record or resource, never from attributes
inside a diagnostic. Free-form messages remain available to existing readers.
"""
import re
from collections.abc import Mapping
from typing import Literal, TypedDict


class Retention(TypedDict):
    kind: Literal["heap.retention", "db.retention"]
    owner: str
    quantity: int


class ReleasePath(TypedDict):
    kind: Literal["release.path"]
    release: str
    operation: str


class ReleaseCheckout(TypedDict):
    kind: Literal["release.checkout"]
    release: str
    operation: str
    wait_ms: int
    held_pct: int


Evidence = Retention | ReleasePath | ReleaseCheckout
_IDENTIFIER = re.compile(r"[a-zA-Z0-9_][\w./:-]{0,127}", re.ASCII)


def _identifier(value):
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value)


def _integer(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        return int(value)
    return value if type(value) is int else None


def normalized_evidence(attributes: Mapping) -> Evidence | None:
    """Decode allowlisted fields from OTLP, Loki metadata or simulator records."""
    def get(name):
        dotted = f"orbit.evidence.{name}"
        flat = dotted.replace(".", "_")
        if dotted in attributes and flat in attributes and attributes[dotted] != attributes[flat]:
            return None
        return attributes.get(dotted, attributes.get(flat))

    kind = get("kind")
    if kind in ("heap.retention", "db.retention"):
        owner, state, quantity = get("owner"), get("owner_state"), _integer(get("quantity"))
        if (state == "completed" and _identifier(owner) and owner.lower() not in {"none", "unknown", "unavailable", "unresolved"}
                and quantity is not None and 0 < quantity < 2**63):
            return {"kind": kind, "owner": owner, "quantity": quantity}
    if kind == "release.path":
        release, operation = get("release"), get("operation")
        if _identifier(release) and _identifier(operation):
            return {"kind": kind, "release": release, "operation": operation}
    if kind == "release.checkout":
        release, operation = get("release"), get("operation")
        wait_ms, held_pct = _integer(get("wait_ms")), _integer(get("held_pct"))
        if (_identifier(release) and _identifier(operation) and wait_ms is not None and 900 <= wait_ms < 2**63
                and held_pct is not None and 80 <= held_pct <= 100):
            return {"kind": kind, "release": release, "operation": operation, "wait_ms": wait_ms, "held_pct": held_pct}
    return None


def evidence_fields(record, attributes):
    fact = normalized_evidence(attributes)
    if fact is not None:
        record["evidence"] = fact
    return record
