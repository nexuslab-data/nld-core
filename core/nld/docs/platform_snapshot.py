"""One snapshot for a whole platform, merged from its projects' snapshots.

The catalog's root site is the same application as a project's site, drawn
from this snapshot: every product's structures, flows and lineage in one
place, so a reader can select across products the way they select across
namespaces, and follow the lineage from one product into the next.

A product is a namespace here. Every namespace is prefixed with the name of
the product declaring it - ``erp`` of ``acquisition_sales`` becomes
``acquisition_sales.erp`` and the product's root its
name - so the namespace scope of the site selects one product, or one of its
namespaces, with no rule of its own. Ids are left as they are: they are what
the products, the state and the links already use.
"""

import datetime

import networkx as nx

from nld.docs.lineage_builder import _compute_layers
from nld.docs.models import (
    ISSUE_KIND_EXTERNAL_REFERENCE,
    NODE_TYPE_FLOW,
    NODE_TYPE_STRUCTURE,
    SNAPSHOT_SCHEMA_VERSION,
    DocsCoverage,
    DocsDocumentationBlock,
    DocsEntitySummary,
    DocsEntityTypeSummary,
    DocsFlowSummary,
    DocsIssue,
    DocsLineage,
    DocsLineageEdge,
    DocsLineageNode,
    DocsNamespaceSummary,
    DocsPlatformIndex,
    DocsProjectSummary,
    DocsSnapshotMeta,
    DocsStructureSummary,
    DocsTermSummary,
    ProjectSnapshot,
)
from nld.service import EntityTypeNames

ISSUE_KIND_PROJECT_NOT_BUILT: str = "project_not_built"
ROOT_NAMESPACES: tuple[str, ...] = ("", ".")


def product_namespace(product: str, namespace: str | None) -> str:
    """Return a product's namespace as the platform names it."""
    if namespace is None or namespace in ROOT_NAMESPACES:
        return product
    return f"{product}.{namespace}"


def _lineage_key(node_type: str, node_id: str) -> str:
    return f"{node_type}:{node_id}"


def _merge_namespaces(
    name: str,
    snapshot: ProjectSnapshot,
) -> list[DocsNamespaceSummary]:
    """List a product's namespaces under the product's own, its README on it."""
    root = DocsNamespaceSummary(
        namespace=name,
        documentation=list(snapshot.project.documentation),
    )
    merged = [root]
    for summary in snapshot.namespaces:
        prefixed = product_namespace(product=name, namespace=summary.namespace)
        if prefixed == name:
            root.entity_counts = dict(summary.entity_counts)
            root.documentation.extend(summary.documentation)
            continue
        merged.append(
            summary.model_copy(update={"namespace": prefixed}),
        )
    return merged


def _merge_lineage(
    snapshots: dict[str, ProjectSnapshot],
    index: DocsPlatformIndex,
) -> DocsLineage:
    """Join the products' lineages into one graph.

    A node a product only references - another product's structure, drawn
    as external in the product's own lineage - is the owner's node here. A
    table a product declares again under its own id stays its own node, and
    is written by the flow writing the original, as the platform index
    already says: the execution lineage crosses products through it.
    """
    nodes: dict[str, DocsLineageNode] = {}
    edges: dict[tuple[str, str], DocsLineageEdge] = {}
    aliases: dict[str, str] = {}
    owner_of_flow = index.flows
    owner_of_structure = index.structures

    for snapshot in snapshots.values():
        for node in snapshot.lineage.nodes:
            if node.external and node.external_id:
                aliases[node.key] = _lineage_key(NODE_TYPE_STRUCTURE, node.external_id)

    def resolved(key: str) -> str:
        return aliases.get(key, key)

    def add_edge(source: str, target: str) -> None:
        edge = DocsLineageEdge(source=source, target=target)
        edges.setdefault((source, target), edge)

    for name, snapshot in snapshots.items():
        for node in snapshot.lineage.nodes:
            key = resolved(node.key)
            known = nodes.get(key)
            if known is not None and not (known.external or known.missing):
                continue
            if known is not None and (node.external or node.missing):
                continue
            is_flow = node.node_type == NODE_TYPE_FLOW
            owners = owner_of_flow if is_flow else owner_of_structure
            node_id = key.partition(":")[2]
            product = owners.get(node_id, name)
            entity_namespace, separator, _ = node_id.rpartition(".")
            nodes[key] = node.model_copy(
                update={
                    "key": key,
                    "node_id": node_id,
                    "label": node_id.rpartition(".")[2],
                    "namespace": product_namespace(
                        product=product,
                        namespace=entity_namespace if separator else None,
                    ),
                    "external": node.external and node_id not in owners,
                    "external_project": (
                        node.external_project if node_id not in owners else None
                    ),
                    "external_id": None,
                }
            )
        for edge in snapshot.lineage.edges:
            add_edge(resolved(edge.source), resolved(edge.target))

    own_writes = {
        (edge.source, edge.target)
        for snapshot in snapshots.values()
        for edge in snapshot.lineage.edges
    }
    for flow_id, structure_id in index.writes:
        source = _lineage_key(NODE_TYPE_FLOW, flow_id)
        target = resolved(_lineage_key(NODE_TYPE_STRUCTURE, structure_id))
        if (source, target) in own_writes or source not in nodes or target not in nodes:
            continue
        add_edge(source, target)

    digraph = nx.DiGraph()
    digraph.add_nodes_from(nodes)
    digraph.add_edges_from(edges)
    layers = _compute_layers(digraph=digraph)
    for key, node in nodes.items():
        node.layer = layers.get(key, 0)
    return DocsLineage(nodes=list(nodes.values()), edges=list(edges.values()))


def _merge_entity_types(
    snapshots: list[ProjectSnapshot],
) -> list[DocsEntityTypeSummary]:
    merged: dict[str, DocsEntityTypeSummary] = {}
    for snapshot in snapshots:
        for entity_type in snapshot.entity_types:
            known = merged.get(entity_type.name)
            if known is None:
                merged[entity_type.name] = entity_type.model_copy()
            else:
                known.count += entity_type.count
    return list(merged.values())


def platform_snapshot(
    snapshots: dict[str, ProjectSnapshot],
    index: DocsPlatformIndex,
    name: str = "platform",
    title: str | None = None,
    environment: str | None = None,
    failures: dict[str, str] | None = None,
    documentation: list[DocsDocumentationBlock] | None = None,
) -> ProjectSnapshot:
    """Merge the snapshots of a catalog's products, in the catalog's order.

    An entity two products declare under the same id is the first one's -
    the catalog lists a product after the ones it reads, so that is the
    product owning it. A product that could not be built is an issue of
    the platform, so its absence shows.
    """
    structures: dict[str, DocsStructureSummary] = {}
    flows: dict[str, DocsFlowSummary] = {}
    entities: dict[str, dict[str, DocsEntitySummary]] = {}
    terms: dict[tuple[str, str], DocsTermSummary] = {}
    namespaces: list[DocsNamespaceSummary] = []
    issues: list[DocsIssue] = []
    coverage = DocsCoverage()

    for product, snapshot in snapshots.items():
        namespaces.extend(_merge_namespaces(name=product, snapshot=snapshot))
        for structure in snapshot.structures:
            structures.setdefault(
                structure.node_id,
                structure.model_copy(
                    update={
                        "namespace": product_namespace(
                            product=product, namespace=structure.namespace
                        )
                    }
                ),
            )
        for flow in snapshot.flows:
            flows.setdefault(
                flow.node_id,
                flow.model_copy(
                    update={
                        "namespace": product_namespace(
                            product=product, namespace=flow.namespace
                        )
                    }
                ),
            )
        for entity_type, entity_list in snapshot.entities.items():
            merged = entities.setdefault(entity_type, {})
            for entity in entity_list:
                merged.setdefault(
                    entity.node_id,
                    entity.model_copy(
                        update={
                            "namespace": product_namespace(
                                product=product, namespace=entity.namespace
                            )
                        }
                    ),
                )
        for term in snapshot.terms:
            terms.setdefault(
                (term.dictionary_node_id, term.name),
                term.model_copy(
                    update={
                        "namespace": product_namespace(
                            product=product, namespace=term.namespace
                        )
                    }
                ),
            )
        # Every product is here: a reference to another one is not an issue.
        issues.extend(
            issue
            for issue in snapshot.issues
            if issue.kind != ISSUE_KIND_EXTERNAL_REFERENCE
        )
        coverage.documented += snapshot.documentation_coverage.documented
        coverage.total += snapshot.documentation_coverage.total
        coverage.missing.extend(snapshot.documentation_coverage.missing)

    for product, error in (failures or {}).items():
        issues.append(
            DocsIssue(
                kind=ISSUE_KIND_PROJECT_NOT_BUILT,
                asset=product,
                message=f"Project '{product}' could not be built: {error}",
            )
        )

    merged_entities = {
        entity_type: list(found.values()) for entity_type, found in entities.items()
    }
    counts: dict[str, int] = {
        EntityTypeNames.STRUCTURE: len(structures),
        EntityTypeNames.DATA_FLOW_DEFINITION: len(flows),
    }
    for entity_type, entity_list in merged_entities.items():
        counts[entity_type] = len(entity_list)
    counts["namespace"] = len(namespaces)
    entity_types = _merge_entity_types(snapshots=list(snapshots.values()))
    for summary in entity_types:
        summary.count = counts.get(summary.name, summary.count)
    first = next(iter(snapshots.values()), None)

    return ProjectSnapshot(
        schema_version=SNAPSHOT_SCHEMA_VERSION,
        meta=DocsSnapshotMeta(
            generated_at=datetime.datetime.now(tz=datetime.UTC),
            generator_version=first.meta.generator_version if first else None,
            environment=environment,
            next_runs=[
                item
                for snapshot in snapshots.values()
                for item in snapshot.meta.next_runs
            ],
        ),
        project=DocsProjectSummary(
            name=name,
            display_name=title,
            documentation=documentation or [],
        ),
        namespaces=sorted(namespaces, key=lambda item: item.namespace),
        entity_types=entity_types,
        structures=list(structures.values()),
        flows=list(flows.values()),
        entities=merged_entities,
        terms=list(terms.values()),
        lineage=_merge_lineage(snapshots=snapshots, index=index),
        counts=counts,
        documentation_coverage=coverage,
        issues=issues,
    )
