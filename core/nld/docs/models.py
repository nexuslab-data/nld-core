import json
from datetime import datetime
from typing import Any

from pydantic import Field as PydanticField

from nld.pydantic import NldBaseModel

SNAPSHOT_SCHEMA_VERSION: str = "1.8"

STATE_SOURCE_API: str = "api"
STATE_SOURCE_FILE: str = "file"
STATE_SOURCE_NONE: str = "none"


class DocsSiteProject(NldBaseModel):
    """One project reachable from a generated site.

    ``state_url`` is where its live state is read, relative to the page:
    the lineage of an execution follows runs into the other projects, and
    the platform site reads every product's state there. ``state_message``
    says why a product has none; ``predecessors`` are the products it
    reads, as the catalog declares them.
    """

    name: str
    title: str | None = None
    href: str
    structures: int = 0
    flows: int = 0
    state_url: str | None = None
    state_message: str | None = None
    predecessors: list[str] = PydanticField(default_factory=list)


class DocsSiteConfig(NldBaseModel):
    """How a generated site reaches its data, written beside it.

    A site served by ``nld docs serve`` reads its state from the local API;
    a site published to a static host reads a ``state.json`` refreshed by a
    scheduled job, or shows no state at all. Keeping that in a file next to
    the page - rather than hard-coded in the script - is what lets the same
    build be served from a laptop, a bucket or an internal host.
    """

    schema_version: str = SNAPSHOT_SCHEMA_VERSION
    base_url: str = "."
    state_source: str = STATE_SOURCE_NONE
    state_url: str | None = None
    state_generated_at: datetime | None = None
    project_name: str | None = None
    projects: list[DocsSiteProject] = PydanticField(default_factory=list)
    platform_href: str | None = None
    platform_index_href: str | None = None
    platform: bool = False
    """The root site of a catalog: every product merged, ``projects`` the
    products, each one's state read where the product publishes it."""


class DocsPlatformIndex(NldBaseModel):
    """What every site of a catalog knows of the other projects.

    Enough to search the whole platform, to open a structure or a flow in
    the project that declares it, and to follow the lineage of an execution
    across projects - without loading their snapshots: ``structures`` and
    ``flows`` name the project declaring each one, ``writes`` and ``reads``
    are the flow-to-structure edges of every project, ``views`` the flows
    that move no data.
    """

    schema_version: str = SNAPSHOT_SCHEMA_VERSION
    projects: list[DocsSiteProject] = PydanticField(default_factory=list)
    structures: dict[str, str] = PydanticField(default_factory=dict)
    flows: dict[str, str] = PydanticField(default_factory=dict)
    views: list[str] = PydanticField(default_factory=list)
    writes: list[tuple[str, str]] = PydanticField(default_factory=list)
    reads: list[tuple[str, str]] = PydanticField(default_factory=list)


NODE_TYPE_FLOW: str = "flow"
NODE_TYPE_STRUCTURE: str = "structure"

ISSUE_KIND_BROKEN_REFERENCE: str = "broken_reference"
ISSUE_KIND_EXTERNAL_REFERENCE: str = "external_reference"
ISSUE_KIND_UNUSED_TEMPLATE: str = "unused_template"
ISSUE_KIND_SCHEDULING: str = "scheduling"


class DocsExpectedRunDependency(NldBaseModel):
    """The predecessor run one expected run of a flow-triggered task waits for.

    ``period_key`` is the period of that run, keyed in the task's calendar
    (the same period, or the previous one), None for ``since_last_run``;
    ``tick`` is when the predecessor is expected to serve it, None when it
    has no calendar or no period.
    """

    task_id: str
    flow_id: str | None = None
    alignment: str
    period_key: str | None = None
    tick: datetime | None = None
    external: bool = False


class DocsExpectedRun(NldBaseModel):
    """One run nld expects of a task: its tick, its period, what it waits for."""

    tick: datetime
    period_key: str
    dependencies: list[DocsExpectedRunDependency] = PydanticField(default_factory=list)


class DocsTaskNextRuns(NldBaseModel):
    """The next runs nld expects of one scheduled task in one environment."""

    environment: str
    task_id: str
    flow_id: str
    runs: list[DocsExpectedRun] = PydanticField(default_factory=list)


class DocsSnapshotMeta(NldBaseModel):
    """What identifies one build of the snapshot, kept apart from its content.

    Everything outside ``meta`` is a pure function of the repository, so two
    builds of the same commit are byte-identical there and a CI diff can
    ignore this block alone.
    """

    generated_at: datetime
    generator_version: str | None = None
    environment: str | None = None
    next_runs: list[DocsTaskNextRuns] = PydanticField(default_factory=list)
    """The next runs of every scheduled task after ``generated_at``: they
    depend on the time of the build, so they live here and not in the
    content."""


class DocsDocumentationBlock(NldBaseModel):
    """A markdown documentation block attached to an asset or a namespace."""

    title: str | None = None
    content: str = ""
    source_path: str | None = None


class DocsFieldSummary(NldBaseModel):
    """One field of a structure, flattened for display.

    The structure page shows the physical table, so template fields are
    listed with the declared ones: ``declared`` is False for a field a
    structure template contributes, and ``from_structure_template`` then
    names that template (``from_template`` names the field template).
    """

    name: str
    data_type: str = ""
    length: int = 0
    precision: int = 0
    default_value: Any = None
    description: str | None = None
    short_description: str | None = None
    characterisations: list[str] = PydanticField(default_factory=list)
    from_template: str | None = None
    from_structure_template: str | None = None
    declared: bool = True
    fields: list["DocsFieldSummary"] = PydanticField(default_factory=list)


class DocsCharacterisationSummary(NldBaseModel):
    """A structure-level characterisation (primary key, unique, index)."""

    characterisation: str
    name: str | None = None
    linked_fields: list[str] = PydanticField(default_factory=list)


class DocsOwnerSummary(NldBaseModel):
    """A resolved owner, with the namespace the declaration came from."""

    team: str
    contact: str | None = None
    source_namespace: str
    via: str | None = None


class DocsUsageReference(NldBaseModel):
    """One place a template or standard is used from.

    ``via`` names the indirection when the usage is not declared on the
    structure itself, e.g. a field template pulled in by a structure template.
    """

    structure_id: str
    field_name: str | None = None
    via: str | None = None


class DocsEntitySummary(NldBaseModel):
    """Any nld entity, rendered generically from its serialised payload.

    ``payload`` is the resolved model dump: it carries every attribute the
    entity type has today and every attribute it gains later, so the docs
    layer never has to be extended when an entity grows a field. The typed
    subclasses (structures, flows) leave it empty, since they already carry
    every attribute the UI renders.
    """

    entity_type: str
    entity_key: str
    name: str
    namespace: str
    node_id: str
    display_name: str
    category: str = ""
    description: str | None = None
    payload: dict[str, Any] = PydanticField(default_factory=dict)
    source_path: str | None = None
    source_text: str | None = None
    documentation: list[DocsDocumentationBlock] = PydanticField(default_factory=list)
    used_by: list[DocsUsageReference] = PydanticField(default_factory=list)


class DocsStructureSummary(DocsEntitySummary):
    """A structure with its fields, keys and lineage neighbours.

    ``audit_id`` points at the ``structure_audit`` entity profiling this
    structure, whose payload is carried once in ``entities``.
    """

    structure_type: str = ""
    connector_type: str | None = None
    database_name: str | None = None
    schema_name: str | None = None
    short_name: str | None = None
    short_description: str | None = None
    tags: list[str] = PydanticField(default_factory=list)
    properties: dict[str, str] = PydanticField(default_factory=dict)
    business_metadata: dict[str, str] = PydanticField(default_factory=dict)
    templates: list[str] = PydanticField(default_factory=list)
    fields: list[DocsFieldSummary] = PydanticField(default_factory=list)
    characterisations: list[DocsCharacterisationSummary] = PydanticField(
        default_factory=list
    )
    primary_key_fields: list[str] = PydanticField(default_factory=list)
    produced_by: list[str] = PydanticField(default_factory=list)
    consumed_by: list[str] = PydanticField(default_factory=list)
    data_owners: list[DocsOwnerSummary] = PydanticField(default_factory=list)
    technical_owners: list[DocsOwnerSummary] = PydanticField(default_factory=list)
    model_links: list[dict[str, Any]] = PydanticField(default_factory=list)
    audit_id: str | None = None
    options: dict[str, Any] = PydanticField(default_factory=dict)
    pre_deployment_sql_hooks: list[str] = PydanticField(default_factory=list)
    post_deployment_sql_hooks: list[str] = PydanticField(default_factory=list)
    enforce_field_order: bool | None = None
    origin: dict[str, Any] | None = None
    stats: dict[str, str | int] | None = None


class DocsFlowPredecessorSummary(NldBaseModel):
    """A predecessor structure of a flow."""

    name: str
    full_path: str
    role: str | None = None
    key_field: str | None = None


class DocsScheduleCalendar(NldBaseModel):
    """The calendar of a scheduled task: its cron, in its timezone, in words.

    ``source_task`` is the schedule-triggered task the cron comes from, the
    root a flow-triggered task inherits it from.
    """

    cron: str
    timezone: str
    source_task: str | None = None
    description: str


class DocsResolvedSchedule(NldBaseModel):
    """What nld derives from a task's trigger in one environment.

    The texts are those of ``nld scheduling info``: the calendar, the
    dependency rule and the cadence. ``cadence_label`` is the short form
    the graphs draw on a box (``daily · 02:00``). The rule fields are only
    set for a flow-triggered task.
    """

    calendar: DocsScheduleCalendar | None = None
    calendar_text: str
    derived_cadence: str
    cadence_text: str
    cadence_below_declared: bool = False
    cadence_explanation: str | None = None
    cadence_label: str
    rule: str | None = None
    min_satisfied: int | None = None
    predecessor_count: int | None = None
    rule_text: str | None = None


class DocsResolvedPredecessor(NldBaseModel):
    """An upstream task the scheduling resolver settled on for one environment.

    ``alignment`` says which of its runs counts, and ``calendar`` is the
    calendar it runs on, when it has one.
    """

    task_id: str
    flow_id: str | None = None
    external: bool = False
    alignment: str = "same_period"
    alignment_text: str | None = None
    calendar: DocsScheduleCalendar | None = None


class DocsFlowScheduleSummary(NldBaseModel):
    """The scheduling of a flow in one environment.

    ``predecessors`` are the preconditions as declared on the trigger;
    ``resolved_predecessors`` are what the ``SchedulingResolver`` settles on
    once the automatic lineage and the additive / subtractive adjustments are
    applied, which is what the scheduler will actually wait for.

    ``timezone`` is the scheduling timezone the environment declares, None
    when its crons run in UTC. ``resolved`` is what nld derives from the
    trigger, None when the environment's scheduling does not resolve.
    """

    environment: str
    task_id: str | None = None
    enabled: bool = True
    trigger_kind: str | None = None
    cron: str | None = None
    predecessors: list[str] = PydanticField(default_factory=list)
    resolved_predecessors: list[DocsResolvedPredecessor] = PydanticField(
        default_factory=list
    )
    resolution_error: str | None = None
    frequency: dict[str, Any] | None = None
    params: dict[str, Any] = PydanticField(default_factory=dict)
    max_attempts: int | None = None
    max_attempts_origin: str | None = None
    timezone: str | None = None
    resolved: DocsResolvedSchedule | None = None


class DocsFlowSummary(DocsEntitySummary):
    """A data flow with its target, sources, strategy and scheduling.

    ``sql_text`` is what the SQL task will execute: the ``<flow>.sql`` file
    sitting next to the definition when there is one, otherwise the query
    rendered from the flow metadata (``sql_auto_rendered``). ``sql`` is the
    SQL configuration block (parameters, hooks, transformation).
    """

    task: str | None = None
    task_type: str | None = None
    target_structure: str | None = None
    write_strategy: str | None = None
    predecessors: list[DocsFlowPredecessorSummary] = PydanticField(default_factory=list)
    incremental: dict[str, Any] | None = None
    sql: dict[str, Any] | None = None
    sql_text: str | None = None
    sql_path: str | None = None
    sql_auto_rendered: bool = False
    sql_rendering_error: str | None = None
    quality_checks: dict[str, Any] | None = None
    params: list[dict[str, Any]] = PydanticField(default_factory=list)
    variables: list[dict[str, Any]] = PydanticField(default_factory=list)
    field_lineage: dict[str, Any] = PydanticField(default_factory=dict)
    schedules: list[DocsFlowScheduleSummary] = PydanticField(default_factory=list)
    owner: DocsOwnerSummary | None = None


class DocsTermTranslationSummary(NldBaseModel):
    """One translation of a business term."""

    language: str
    name: str
    plural: str | None = None
    synonyms: list[str] = PydanticField(default_factory=list)


class DocsTermSummary(NldBaseModel):
    """A business dictionary term, flattened for search and display."""

    name: str
    dictionary: str
    dictionary_node_id: str
    namespace: str
    language: str | None = None
    plural: str | None = None
    description: str | None = None
    synonyms: list[str] = PydanticField(default_factory=list)
    related_terms: list[str] = PydanticField(default_factory=list)
    translations: list[DocsTermTranslationSummary] = PydanticField(default_factory=list)


class DocsNamespaceSummary(NldBaseModel):
    """One namespace of the project and what it holds."""

    namespace: str
    entity_counts: dict[str, int] = PydanticField(default_factory=dict)
    documentation: list[DocsDocumentationBlock] = PydanticField(default_factory=list)


class DocsEntityTypeSummary(NldBaseModel):
    """One entity type of the registry, as the UI needs to present it."""

    name: str
    display_name: str
    category: str = ""
    folder_name: str = ""
    search_direction: str = ""
    count: int = 0


class DocsLineageNode(NldBaseModel):
    """A node of the lineage graph, with its computed layer.

    ``key`` is ``<node_type>:<node_id>``: a flow and the structure it writes
    may carry the same entity id, so the id alone cannot identify a node.
    ``missing`` marks a node a flow references but that no asset declares.
    ``external`` marks one declared by another project of the platform,
    which a single-project build cannot tell apart from a missing one -
    so it is only ever set when a catalog build says so. ``external_id``
    is the id that project declares it under, when it is not this one.
    """

    key: str
    node_id: str
    node_type: str
    external: bool = False
    external_project: str | None = None
    external_id: str | None = None
    label: str
    namespace: str | None = None
    layer: int = 0
    missing: bool = False


class DocsLineageEdge(NldBaseModel):
    """A directed edge of the lineage graph, between two node keys."""

    source: str
    target: str


class DocsLineage(NldBaseModel):
    """The whole flow dependency graph, laid out in layers."""

    nodes: list[DocsLineageNode] = PydanticField(default_factory=list)
    edges: list[DocsLineageEdge] = PydanticField(default_factory=list)


class DocsConnectionSummary(NldBaseModel):
    """A connection the project references, without any credential.

    Only connections the assets name are listed, so the snapshot describes
    the project and not the config folder of whoever built it. The type is
    filled in when the local configuration resolves the name.
    """

    name: str
    connector_type: str | None = None
    referenced_by: list[str] = PydanticField(default_factory=list)


class DocsProjectSummary(NldBaseModel):
    """The project identity and configuration, credentials excluded."""

    name: str
    # What people call the project; the pages show it in place of ``name``.
    display_name: str | None = None
    version: str | None = None
    entity_path: str = "."
    default_environment: str | None = None
    environments: list[str] = PydanticField(default_factory=list)
    properties: dict[str, str] = PydanticField(default_factory=dict)
    variables: dict[str, str] = PydanticField(default_factory=dict)
    metadata_backend_connector: str | None = None
    connections: list[DocsConnectionSummary] = PydanticField(default_factory=list)
    documentation: list[DocsDocumentationBlock] = PydanticField(default_factory=list)


class DocsCoverage(NldBaseModel):
    """Documentation coverage over the documentable assets."""

    documented: int = 0
    total: int = 0
    missing: list[str] = PydanticField(default_factory=list)

    @property
    def ratio(self) -> float:
        """Share of documented assets, 0.0 when there is nothing to document."""
        if self.total == 0:
            return 0.0
        return self.documented / self.total


class DocsIssue(NldBaseModel):
    """One inconsistency found while reading the repository.

    ``broken_reference`` issues name an asset pointing at something that does
    not exist (a flow source, a model link side); ``external_reference``
    names one resolved by another project of the platform, which only a
    catalog build can tell apart; ``unused_template`` names a template no
    structure uses; ``scheduling`` is a finding of the scheduling
    validation, a warning that never fails ``nld docs check``. Only
    ``broken_reference`` is an error.
    """

    kind: str
    asset: str
    message: str
    reference: str | None = None


class ProjectSnapshot(NldBaseModel):
    """The whole nld project as one serialisable document.

    Built from the repository content alone — no database is contacted — so
    it can be produced in CI, diffed between commits (ignoring ``meta``) and
    served offline.
    """

    schema_version: str = SNAPSHOT_SCHEMA_VERSION
    meta: DocsSnapshotMeta
    project: DocsProjectSummary
    namespaces: list[DocsNamespaceSummary] = PydanticField(default_factory=list)
    entity_types: list[DocsEntityTypeSummary] = PydanticField(default_factory=list)
    structures: list[DocsStructureSummary] = PydanticField(default_factory=list)
    flows: list[DocsFlowSummary] = PydanticField(default_factory=list)
    entities: dict[str, list[DocsEntitySummary]] = PydanticField(default_factory=dict)
    terms: list[DocsTermSummary] = PydanticField(default_factory=list)
    lineage: DocsLineage = PydanticField(default_factory=DocsLineage)
    counts: dict[str, int] = PydanticField(default_factory=dict)
    documentation_coverage: DocsCoverage = PydanticField(default_factory=DocsCoverage)
    issues: list[DocsIssue] = PydanticField(default_factory=list)

    @property
    def broken_references(self) -> list[DocsIssue]:
        """Return the issues that point at something missing."""
        return [
            issue for issue in self.issues if issue.kind == ISSUE_KIND_BROKEN_REFERENCE
        ]

    def content_json(self) -> str:
        """Serialise everything but ``meta``, for a build-to-build comparison."""
        return json.dumps(
            self.model_dump(
                mode="json",
                exclude={"meta"},
            ),
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
