"""Validate the recorded release lineage before a rollback."""


def rollback_chain(changes, service, target_version):
    active = [c for c in changes if c["service"] == service and not c.get("rolled_back")]
    matches = [i for i, change in enumerate(active) if change["previous"] == target_version]
    if len(matches) != 1:
        raise ValueError(f"no unique change on {service} to roll back to {target_version}")
    first = matches[0]
    kind = active[first]["kind"]
    chain = [c for c in active[first:] if c["kind"] == kind]
    refs = [target_version, *(c["ref"] for c in chain)]
    if len(set(refs)) != len(refs) or any(c["previous"] != ref for c, ref in zip(chain, refs)):
        raise ValueError(f"ambiguous change history on {service}")
    if kind == "config" and len(chain) != 1:
        raise ValueError(f"configuration rollback on {service} would undo multiple changes")
    return chain


def release_identity(chain):
    return [[c["t"], c["previous"], c["ref"]] for c in chain]
