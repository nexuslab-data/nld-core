from typing import TYPE_CHECKING

from nld.flow.definition import NamespacedDataFlowDefinition
from nld.misc import FindingSeverity, ValidationFinding
from nld.pydantic import NldBaseModel
from nld.scheduling.calendar import ScheduleCadence, is_cadence_below_declared
from nld.scheduling.config import ReadBuilderCheckLevel, SchedulingNamespaceConfig
from nld.scheduling.models import (
    DependencyAlignment,
    DependencyRule,
    ExecutionFrequency,
)
from nld.scheduling.scheduling_exceptions import NldSchedulingCycleError
from nld.scheduling.services.graph import (
    NAMESPACE_ATTRIBUTE,
    TASK_NAME_ATTRIBUTE,
    TRIGGER_KIND_ATTRIBUTE,
    SchedulingGraph,
)
from nld.scheduling.services.resolver import (
    SchedulingResolver,
    build_structure_writer_index,
)
from nld.utils import NldStrEnum, shared_structure_owner

if TYPE_CHECKING:
    from nld.service import NldEntityRegistry

_ON_DEMAND_EXPLANATION = (
    ": the task is disabled, has no trigger, or waits on an inactive predecessor"
)


class SchedulingCheckName(NldStrEnum):
    """Name of a check ``SchedulingValidator.collect_findings`` runs."""

    CADENCE_BELOW_DECLARED = "cadence_below_declared"
    CRON_NOT_PORTABLE = "cron_not_portable"
    FREQUENCY_UNDECLARED = "frequency_undeclared"
    MIN_SATISFIED_OUT_OF_BOUNDS = "min_satisfied_out_of_bounds"
    PREDECESSORS_CALENDAR_MISMATCH = "predecessors_calendar_mismatch"
    PREVIOUS_PERIOD_WITHOUT_CALENDAR = "previous_period_without_calendar"
    READ_BUILDER_NOT_PREDECESSOR = "read_builder_not_predecessor"
    TIMEZONE_UNSET = "timezone_unset"


class SchedulingValidationFinding(ValidationFinding):
    """A finding of the scheduling validation of one environment.

    ``entity`` is the task (or node) id the finding is about, or the
    environment name for an environment-wide finding, ``check`` the
    ``SchedulingCheckName`` that raised it.

    Example:
        >>> SchedulingValidationFinding(
        ...     check=SchedulingCheckName.FREQUENCY_UNDECLARED,
        ...     entity="sales.load_customer",
        ...     environment="prd",
        ...     message="scheduled in 'prd' but declares no frequency",
        ...     severity=FindingSeverity.WARNING,
        ... ).render_line()
        "sales.load_customer: scheduled in 'prd' but declares no frequency"
    """

    check: str
    environment: str


class _ReadBuilder(NldBaseModel):
    """The scheduled builder of an object a flow reads.

    ``builder_node_ids`` are the builder's node ids in its own graph,
    ``expected_ids`` the ids the validated graph names it by (a local node id,
    or ``<nld_project>.<task_name>`` for an external builder), ``nld_project``
    the project owning it, None when local.
    """

    builder_node_ids: list[str]
    expected_ids: list[str]
    nld_project: str | None


class SchedulingValidator:
    """Validates the scheduling graph of a single environment.

    Validation resolves every flow reference (a dangling reference raises) and
    asserts the environment's trigger graph is acyclic. It is environment
    scoped on purpose: a cycle can exist in one environment's derived graph
    while another stays acyclic because a flow is disabled there.

    ``collect_findings`` then checks the calendars the resolver derived, in
    the environment's scheduling ``timezone``:

    - error ``cron_not_portable``: a cron outside the portable subset;
    - error ``min_satisfied_out_of_bounds``: an ``at_least`` rule asking for
      more predecessors than the task has;
    - error ``previous_period_without_calendar``: a ``previous_period``
      alignment on a predecessor that runs on demand, so has no period;
    - warning ``cadence_below_declared``: a task that runs less often than
      its declared frequency, a task that will not run on its own included;
    - warning ``frequency_undeclared``: a scheduled task without frequency;
    - warning ``predecessors_calendar_mismatch``: a flow-triggered task whose
      ``same_period`` predecessors share no calendar;
    - warning ``read_builder_not_predecessor``: a flow-triggered task whose flow
      reads an object (a ``predecessors`` structure of the flow) that a
      scheduled task builds, when that builder is neither the task, nor one of
      its predecessors, nor an ancestor of one: the flow may run before the
      object is built. Its severity is ``read_builder_check`` of the task's
      namespace (``warning`` by default, ``error`` or ``off``). A builder in
      another product is checked only when ``upstream_graphs`` and
      ``upstream_writers`` are given. Limits: an external predecessor without
      ``nld_project`` is not matched, a read no flow writes is skipped, and
      only membership is verified (with ``any`` or ``at_least`` the builder
      may be a predecessor and yet not have run);
    - warning ``timezone_unset``: scheduled tasks evaluated in UTC because the
      environment declares no timezone.

    Example:
        >>> validator = SchedulingValidator(
        ...     environment="prd",
        ...     registry=registry,
        ...     timezone="Europe/Paris",
        ... )  # doctest: +SKIP
        >>> findings = validator.collect_findings(
        ...     graph=validator.validate(),
        ... )  # doctest: +SKIP
    """

    def __init__(
        self,
        environment: str,
        registry: "NldEntityRegistry",
        timezone: str | None = None,
        upstream_graphs: dict[str, SchedulingGraph] | None = None,
        project_name: str | None = None,
        scheduling_namespace_config: SchedulingNamespaceConfig | None = None,
        upstream_writers: dict[str, dict[str, str]] | None = None,
    ) -> None:
        self._environment = environment
        self._registry = registry
        self._timezone = timezone
        self._upstream_graphs = upstream_graphs
        self._project_name = project_name
        self._scheduling_namespace_config = scheduling_namespace_config
        self._upstream_writers = upstream_writers
        self._catalog_owners: dict[str, str] = {}
        self._flows_by_id: dict[str, NamespacedDataFlowDefinition] = {}
        self._local_writers: dict[str, str] = {}

    def validate(self) -> SchedulingGraph:
        """Resolve and validate the graph, raising on cycles."""
        graph = SchedulingResolver(
            environment=self._environment,
            registry=self._registry,
            timezone=self._timezone,
            upstream_graphs=self._upstream_graphs,
        ).resolve()
        cycle = graph.find_cycle()
        if cycle is not None:
            raise NldSchedulingCycleError(cycle=cycle)
        return graph

    def collect_findings(
        self,
        graph: SchedulingGraph,
    ) -> list[SchedulingValidationFinding]:
        """Check the calendars of a resolved graph.

        Args:
            graph: The graph ``validate`` returned for this environment.

        Returns:
            The findings, sorted by entity then check.
        """
        findings: list[SchedulingValidationFinding] = []
        self._index_reads()
        local_node_ids = graph.local_node_ids()
        for node_id in local_node_ids:
            findings.extend(
                self._check_node(
                    graph=graph,
                    node_id=node_id,
                )
            )
        findings.extend(self._check_inactive_tasks())
        if local_node_ids and self._timezone is None:
            findings.append(
                self._build_finding(
                    check=SchedulingCheckName.TIMEZONE_UNSET,
                    entity=self._environment,
                    message=(
                        "declares no scheduling timezone, so crons are evaluated "
                        "in UTC: set environments.values."
                        f"{self._environment}.scheduling.timezone in nld_project.yml"
                    ),
                )
            )
        return sorted(
            findings,
            key=lambda finding: (finding.entity, finding.check),
        )

    def _check_node(
        self,
        graph: SchedulingGraph,
        node_id: str,
    ) -> list[SchedulingValidationFinding]:
        """Check the cron, the cadence and the predecessors of one local node."""
        findings: list[SchedulingValidationFinding] = []
        cron_error = graph.get_cron_error(node_id)
        if cron_error is not None:
            findings.append(
                self._build_finding(
                    check=SchedulingCheckName.CRON_NOT_PORTABLE,
                    entity=node_id,
                    message=cron_error,
                    severity=FindingSeverity.ERROR,
                )
            )
        derived = graph.get_derived_cadence(node_id)
        declared = graph.get_frequency(node_id)
        below = self._check_cadence(
            entity=node_id,
            derived=derived,
            declared=declared,
        )
        if below is not None:
            findings.append(below)
        if declared is None:
            findings.append(
                self._build_finding(
                    check=SchedulingCheckName.FREQUENCY_UNDECLARED,
                    entity=node_id,
                    message=(
                        f"scheduled in '{self._environment}' but declares no "
                        f"frequency (derived cadence '{derived}')"
                    ),
                )
            )
        if graph.get_node_attributes(node_id)[TRIGGER_KIND_ATTRIBUTE] == "flow":
            for check in [
                self._check_predecessor_calendars,
                self._check_min_satisfied,
                self._check_previous_period_predecessors,
            ]:
                finding = check(
                    graph=graph,
                    node_id=node_id,
                )
                if finding is not None:
                    findings.append(finding)
            findings.extend(
                self._check_read_builders(
                    graph=graph,
                    node_id=node_id,
                )
            )
        return findings

    def _check_inactive_tasks(self) -> list[SchedulingValidationFinding]:
        """Check the tasks declared for the environment that will not run there.

        Such a task has no node, so it is on demand: a declared frequency
        promises runs that never happen.
        """
        findings: list[SchedulingValidationFinding] = []
        for flow_task in self._registry.get_flow_task_dict().values():
            model = flow_task.model
            if model.for_environment(self._environment) is None:
                continue
            if model.is_active_in(self._environment):
                continue
            below = self._check_cadence(
                entity=flow_task.id,
                derived=ScheduleCadence.ON_DEMAND,
                declared=model.resolved_frequency(self._environment),
            )
            if below is not None:
                findings.append(below)
        return findings

    def _check_cadence(
        self,
        entity: str,
        derived: ScheduleCadence,
        declared: ExecutionFrequency | None,
    ) -> SchedulingValidationFinding | None:
        """Return a finding when a task runs less often than it declares."""
        if not is_cadence_below_declared(
            derived,
            declared=declared,
        ):
            return None
        message = (
            f"derived cadence '{derived}' is less frequent than the declared "
            f"frequency '{declared}'"
        )
        if derived == ScheduleCadence.ON_DEMAND:
            message += _ON_DEMAND_EXPLANATION
        return self._build_finding(
            check=SchedulingCheckName.CADENCE_BELOW_DECLARED,
            entity=entity,
            message=message,
        )

    def _check_predecessor_calendars(
        self,
        graph: SchedulingGraph,
        node_id: str,
    ) -> SchedulingValidationFinding | None:
        """Return a finding when the calendars of a node's predecessors differ.

        Only the ``same_period`` predecessors are compared, since the others
        do not line their runs up by period. Predecessors without a calendar
        are left out: the cadence checks report them, not the calendar check.
        """
        upstream_calendars = [
            (upstream_id, calendar)
            for upstream_id in graph.upstream_node_ids(node_id)
            if graph.get_predecessor_alignment(
                node_id,
                predecessor_id=upstream_id,
            )
            == DependencyAlignment.SAME_PERIOD
            and (calendar := graph.get_calendar(upstream_id)) is not None
        ]
        if len(upstream_calendars) < 2:
            return None
        first = upstream_calendars[0][1]
        if all(
            calendar.shares_periods_with(first) for _, calendar in upstream_calendars
        ):
            return None
        listed = ", ".join(
            f"{upstream_id} ({calendar.describe()})"
            for upstream_id, calendar in upstream_calendars
        )
        return self._build_finding(
            check=SchedulingCheckName.PREDECESSORS_CALENDAR_MISMATCH,
            entity=node_id,
            message=f"its same_period predecessors share no calendar: {listed}",
        )

    def _check_min_satisfied(
        self,
        graph: SchedulingGraph,
        node_id: str,
    ) -> SchedulingValidationFinding | None:
        """Return an error when ``at_least`` asks for too many predecessors.

        The bound needs the derived lineage, so the model cannot check it
        when the YAML is loaded: the resolver leaves such a task unknown.
        """
        min_satisfied = graph.get_min_satisfied(node_id)
        if graph.get_rule(node_id) != DependencyRule.AT_LEAST or min_satisfied is None:
            return None
        predecessor_count = graph.count_effective_predecessors(node_id)
        if min_satisfied <= predecessor_count:
            return None
        return self._build_finding(
            check=SchedulingCheckName.MIN_SATISFIED_OUT_OF_BOUNDS,
            entity=node_id,
            message=(
                f"rule 'at_least' asks for {min_satisfied} predecessor(s) "
                f"(min_satisfied), more than its {predecessor_count} effective "
                "predecessor(s)"
            ),
            severity=FindingSeverity.ERROR,
        )

    def _check_previous_period_predecessors(
        self,
        graph: SchedulingGraph,
        node_id: str,
    ) -> SchedulingValidationFinding | None:
        """Return an error for ``previous_period`` on an on-demand predecessor.

        A predecessor that is not scheduled, or runs on demand, has no
        period, so no previous one. An unknown predecessor, such as an
        external one outside the loaded projects, raises nothing.
        """
        inactive_ids = graph.get_inactive_predecessors(node_id)
        on_demand_ids = sorted(
            predecessor_id
            for predecessor_id in graph.upstream_node_ids(node_id) + inactive_ids
            if graph.get_predecessor_alignment(
                node_id,
                predecessor_id=predecessor_id,
            )
            == DependencyAlignment.PREVIOUS_PERIOD
            and (
                predecessor_id in inactive_ids
                or graph.get_derived_cadence(predecessor_id)
                == ScheduleCadence.ON_DEMAND
            )
        )
        if not on_demand_ids:
            return None
        return self._build_finding(
            check=SchedulingCheckName.PREVIOUS_PERIOD_WITHOUT_CALENDAR,
            entity=node_id,
            message=(
                "aligns previous_period on predecessors that run on demand and "
                f"have no calendar ({', '.join(on_demand_ids)}); use "
                "since_last_run for them"
            ),
            severity=FindingSeverity.ERROR,
        )

    def _index_reads(self) -> None:
        """Index the local flows, their targets and the other products' targets."""
        flows = list(self._registry.get_data_flow_definition_dict().values())
        self._flows_by_id = {flow.id: flow for flow in flows}
        self._local_writers = build_structure_writer_index(flows=flows)
        self._catalog_owners = {}
        for owner in sorted(self._upstream_writers or {}):
            for structure_id in (self._upstream_writers or {})[owner]:
                self._catalog_owners.setdefault(structure_id, owner)

    def _check_read_builders(
        self,
        graph: SchedulingGraph,
        node_id: str,
    ) -> list[SchedulingValidationFinding]:
        """Return a finding per object read whose builder is not a predecessor.

        The objects read are the structures the flow declares in its
        ``predecessors``; their builder is the task scheduling the flow that
        writes them. A builder is covered when it is the task itself or runs
        before it: any ancestor of the task in the graph.
        """
        if graph.get_trigger_kind(node_id) != "flow":
            return []
        namespace = graph.get_node_attributes(node_id)[NAMESPACE_ATTRIBUTE]
        level = (
            ReadBuilderCheckLevel.WARNING
            if self._scheduling_namespace_config is None
            else self._scheduling_namespace_config.get_read_builder_check(
                namespace=namespace,
            )
        )
        if level == ReadBuilderCheckLevel.OFF:
            return []
        flow_id = graph.get_flow_id(node_id)
        flow = self._flows_by_id.get(flow_id) if flow_id is not None else None
        if flow is None:
            return []
        ancestors = set(
            graph.get_lineage_subgraph(node_id, downstream=False).node_ids,
        ) - {node_id}
        severity = (
            FindingSeverity.ERROR
            if level == ReadBuilderCheckLevel.ERROR
            else FindingSeverity.WARNING
        )
        findings: list[SchedulingValidationFinding] = []
        for structure_id in sorted(
            {
                str(predecessor.full_path)
                for predecessor in flow.model.predecessors.values()
            }
        ):
            builder = self._find_read_builder(
                graph=graph,
                structure_id=structure_id,
            )
            if builder is None:
                continue
            if builder.nld_project is None and node_id in builder.builder_node_ids:
                continue
            if self._is_covered(
                graph=graph,
                builder=builder,
                ancestors=ancestors,
            ):
                continue
            findings.append(
                self._build_finding(
                    check=SchedulingCheckName.READ_BUILDER_NOT_PREDECESSOR,
                    entity=node_id,
                    message=self._describe_read_builder(
                        graph=graph,
                        node_id=node_id,
                        structure_id=structure_id,
                        builder=builder,
                    ),
                    severity=severity,
                )
            )
        return findings

    def _find_read_builder(
        self,
        graph: SchedulingGraph,
        structure_id: str,
    ) -> _ReadBuilder | None:
        """Return the scheduled builder of a structure, None when there is none.

        The structure is looked up among this project's flows first, then, when
        the other products are known, among theirs.
        """
        local_flow_id = self._local_writers.get(structure_id)
        if local_flow_id is not None:
            node_ids = graph.find_node_ids_by_flow_id(local_flow_id)
            if not node_ids:
                return None
            return _ReadBuilder(
                builder_node_ids=node_ids,
                expected_ids=node_ids,
                nld_project=None,
            )
        if not self._upstream_writers or self._upstream_graphs is None:
            return None
        resolved = shared_structure_owner(
            structure_id,
            owners=self._catalog_owners,
            project_name=self._project_name or "",
        )
        if resolved is None:
            return None
        owner, owner_structure_id = resolved
        upstream_graph = self._upstream_graphs.get(owner)
        upstream_flow_id = self._upstream_writers[owner].get(owner_structure_id)
        if upstream_graph is None or upstream_flow_id is None:
            return None
        builder_node_ids = upstream_graph.find_node_ids_by_flow_id(upstream_flow_id)
        if not builder_node_ids:
            return None
        return _ReadBuilder(
            builder_node_ids=builder_node_ids,
            expected_ids=sorted(
                f"{owner}."
                f"{upstream_graph.get_node_attributes(node_id)[TASK_NAME_ATTRIBUTE]}"
                for node_id in builder_node_ids
            ),
            nld_project=owner,
        )

    def _is_covered(
        self,
        graph: SchedulingGraph,
        builder: _ReadBuilder,
        ancestors: set[str],
    ) -> bool:
        """Whether a builder has run before the task, as one of its ancestors."""
        if any(expected_id in ancestors for expected_id in builder.expected_ids):
            return True
        if builder.nld_project is None or self._upstream_graphs is None:
            return False
        upstream_graph = self._upstream_graphs.get(builder.nld_project)
        if upstream_graph is None:
            return False
        builder_ids = set(builder.builder_node_ids)
        for ancestor_id in sorted(ancestors):
            for upstream_id in self._find_upstream_nodes(
                graph=graph,
                node_id=ancestor_id,
                nld_project=builder.nld_project,
            ):
                reached = set(
                    upstream_graph.get_lineage_subgraph(
                        upstream_id,
                        downstream=False,
                    ).node_ids
                )
                if reached & builder_ids:
                    return True
        return False

    def _find_upstream_nodes(
        self,
        graph: SchedulingGraph,
        node_id: str,
        nld_project: str,
    ) -> list[str]:
        """Return the nodes, in a product's own graph, of an external node of it."""
        attributes = graph.get_node_attributes(node_id)
        if attributes[NAMESPACE_ATTRIBUTE] != nld_project or not attributes.get(
            "external"
        ):
            return []
        upstream_graph = (self._upstream_graphs or {}).get(nld_project)
        if upstream_graph is None:
            return []
        return upstream_graph.find_node_ids_by_task_name(
            attributes[TASK_NAME_ATTRIBUTE],
        )

    def _describe_read_builder(
        self,
        graph: SchedulingGraph,
        node_id: str,
        structure_id: str,
        builder: _ReadBuilder,
    ) -> str:
        """Word the finding: what is read, who builds it, who stands in for it."""
        expected = " or ".join(
            f"'{expected_id}'" for expected_id in builder.expected_ids
        )
        direct = graph.upstream_node_ids(node_id)
        stand_ins = self._find_stand_ins(
            graph=graph,
            builder=builder,
            direct=direct,
        )
        if stand_ins:
            listed = ", ".join(f"'{stand_in}'" for stand_in in stand_ins)
            return (
                f"reads '{structure_id}', built by {expected}, which is not a "
                f"predecessor: the declared predecessor(s) {listed} run before "
                f"that builder; wait on {expected} instead"
            )
        declared = ", ".join(
            f"'{predecessor_id}'"
            for predecessor_id in sorted(
                [*direct, *graph.get_inactive_predecessors(node_id)],
            )
        )
        return (
            f"reads '{structure_id}', built by {expected}, which is not a "
            f"predecessor (declared predecessors: {declared or 'none'}); add "
            f"{expected} to its predecessors"
        )

    def _find_stand_ins(
        self,
        graph: SchedulingGraph,
        builder: _ReadBuilder,
        direct: list[str],
    ) -> list[str]:
        """Return the direct predecessors that run before the builder."""
        builder_graph: SchedulingGraph | None = graph
        if builder.nld_project is not None:
            builder_graph = (self._upstream_graphs or {}).get(builder.nld_project)
        if builder_graph is None:
            return []
        builder_ancestors: set[str] = set()
        for builder_id in builder.builder_node_ids:
            builder_ancestors |= set(
                builder_graph.get_lineage_subgraph(
                    builder_id, downstream=False
                ).node_ids
            ) - {builder_id}
        if builder.nld_project is None:
            return sorted(d for d in direct if d in builder_ancestors)
        return sorted(
            predecessor_id
            for predecessor_id in direct
            if builder_ancestors.intersection(
                self._find_upstream_nodes(
                    graph=graph,
                    node_id=predecessor_id,
                    nld_project=builder.nld_project,
                )
            )
        )

    def _build_finding(
        self,
        check: SchedulingCheckName,
        entity: str,
        message: str,
        severity: str = FindingSeverity.WARNING,
    ) -> SchedulingValidationFinding:
        """Build a finding of this environment."""
        return SchedulingValidationFinding(
            check=check,
            entity=entity,
            environment=self._environment,
            message=message,
            severity=severity,
        )
