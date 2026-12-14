"""Helpers matching a reference to a structure of another project."""


def shared_structure_owner(
    reference: str,
    owners: dict[str, str],
    project_name: str,
) -> tuple[str, str] | None:
    """Return the other project declaring a referenced structure, and its id.

    A product reads another's structure by that structure's own id, or by
    that id under a prefix of its own naming the product - for instance
    ``acquisition.sales.erp.v_order`` for the ``erp.v_order`` of the
    sales acquisition product. The longest id the reference ends
    with, at a namespace boundary and namespace included, is the one read;
    a bare name is never matched, it would be a guess.
    """
    owner = owners.get(reference)
    if owner is not None and owner != project_name:
        return owner, reference
    segments = reference.split(".")
    for start in range(1, len(segments) - 1):
        candidate = ".".join(segments[start:])
        owner = owners.get(candidate)
        if owner is not None and owner != project_name:
            return owner, candidate
    return None
