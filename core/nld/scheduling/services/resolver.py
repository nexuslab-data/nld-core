from collections.abc import Iterable
from typing import TYPE_CHECKING

from nld.flow.definition import DataFlowDefinition, NamespacedDataFlowDefinition
from nld.pydantic import NldEntityReference, NldNamespace
from nld.scheduling.calendar import (
    ScheduleCadence,
    ScheduleCalendar,
    combine_cadences,
    parse_portable_cron,
)
from nld.scheduling.models import (
    DEFAULT_PRECONDITION_STATES,
    DependencyAlignment,
    DependencyRule,
    FlowTask,
    FlowTrigger,
    NamespacedFlowTaskModel,
    ScheduleTrigger,
    SchedulingExecutionState,
)
from nld.scheduling.scheduling_exceptions import (
    NldSchedulingCronError,
    NldSchedulingPredecessorError,
    NldSchedulingReferenceError,
)
from nld.scheduling.services.graph import (
    CRON_ATTRIBUTE,
    TRIGGER_KIND_ATTRIBUTE,
    SchedulingGraph,
)

if TYPE_CHECKING:
    from nld.service import NldEntityRegistry

DEFAULT_SCHEDULING_TIMEZONE = "UTC"


def build_structure_writer_index(
    flows: Iterable[NamespacedDataFlowDefinition],
) -> dict[str, str]:
    """Map each structure id to the id of the flow writing it.

    Flows without a target structure are skipped. When several flows write the
    same structure, the last one wins.
    """
    index: dict[str, str] = {}
    for flow in flows:
        target_structure = flow.model.target_structure
        if target_structure is not None:
            index[str(target_structure)] = flow.id
    return index


class SchedulingResolver:
    """Resolves the active scheduling graph for a single environment.

    Nodes are FlowTask entities active in the requested environment.
    Flow-trigger preconditions reference upstream tasks, so a task's trigger
    can depend on another task. When a flow trigger has no explicit
    preconditions, upstream tasks are derived from the flow dependency graph
    (a task is upstream when the flow it schedules produces a structure that
    is a predecessor of this task's flow).

    Tasks may share a name across namespaces, like the flows they schedule.
    A bare ``flow`` or predecessor reference (``load_customer``) is therefore
    looked up in the declaring task's own namespace first, then project-wide.

    Each flow-triggered node carries its trigger's dependency ``rule`` and
    ``min_satisfied``, and each edge into it the effective ``alignment`` of
    that predecessor (its own, else the trigger's). A predecessor declared
    twice with different alignments raises.

    Once the edges are known, every node gets its calendar and its derived
    cadence. A schedule-triggered task gets its cron's calendar, evaluated
    in ``timezone`` (UTC when None). A flow-triggered task runs at the
    cadence its rule picks among its predecessors' (``combine_cadences``):
    the least frequent for ``all``, the most frequent for ``any``. A
    predecessor that is not scheduled counts as on demand. The task
    inherits a calendar when the predecessors that run share one: the same
    timezone, and the same cron or the same daily, weekly or monthly
    cadence. An external predecessor gets its calendar from
    ``upstream_graphs``, the resolved graphs of the other projects keyed by
    nld project name, and stays unknown without them. A cron outside the
    portable subset never raises here: the node records the error, which
    ``SchedulingValidator`` reports.

    Example:
        >>> graph = SchedulingResolver(
        ...     environment="prd",
        ...     registry=registry,
        ...     timezone="Europe/Paris",
        ... ).resolve()  # doctest: +SKIP
        >>> graph.get_derived_cadence("sales.load_customer")  # doctest: +SKIP
        <ScheduleCadence.DAILY: 'daily'>
    """

    def __init__(
        self,
        environment: str,
        registry: "NldEntityRegistry",
        timezone: str | None = None,
        upstream_graphs: dict[str, SchedulingGraph] | None = None,
    ) -> None:
        self._environment = environment
        self._registry = registry
        self._flow_by_id: dict[str, NamespacedDataFlowDefinition] = {}
        self._structure_to_flow_id: dict[str, str] = {}
        self._task_by_id: dict[str, NamespacedFlowTaskModel] = {}
        self._timezone = (
            timezone if timezone is not None else DEFAULT_SCHEDULING_TIMEZONE
        )
        self._upstream_graphs = dict(upstream_graphs or {})
        self._external_sources: dict[str, tuple[str | None, str]] = {}

    def resolve(self) -> SchedulingGraph:
        """Build the environment's SchedulingGraph."""
        self._build_flow_indexes()
        flow_tasks = self._registry.get_flow_task_dict().values()
        self._task_by_id = {task.id: task for task in flow_tasks}
        self._external_sources = {}

        graph = SchedulingGraph()
        # node_id -> (namespaced task, scheduled flow id)
        active_nodes: dict[str, tuple[NamespacedFlowTaskModel, str]] = {}
        # scheduled flow id -> task node id (for derivation)
        flow_id_to_node: dict[str, str] = {}

        for task in flow_tasks:
            model = task.model
            if not model.is_active_in(self._environment):
                continue
            env_scheduling = model.for_environment(self._environment)
            if env_scheduling is None or env_scheduling.trigger is None:
                continue
            flow_id = self._resolve_flow_reference(
                model.flow,
                task_id=task.id,
                task_namespace=task.namespace,
            ).id
            trigger = env_scheduling.trigger
            cron = trigger.cron if isinstance(trigger, ScheduleTrigger) else None
            graph.add_task(
                node_id=task.id,
                namespace=str(task.namespace),
                task_name=model.name,
                trigger_kind=trigger.kind,
                cron=cron,
                params=model.merged_params(self._environment),
                frequency=model.resolved_frequency(self._environment),
                rule=trigger.rule if isinstance(trigger, FlowTrigger) else None,
                min_satisfied=(
                    trigger.min_satisfied if isinstance(trigger, FlowTrigger) else None
                ),
                flow_id=flow_id,
            )
            active_nodes[task.id] = (task, flow_id)
            flow_id_to_node[flow_id] = task.id

        self._add_trigger_edges(
            graph=graph,
            active_nodes=active_nodes,
            flow_id_to_node=flow_id_to_node,
        )
        # Last, because adding an external source resets its node attributes.
        self._derive_schedules(graph=graph)
        return graph

    def _add_trigger_edges(
        self,
        graph: SchedulingGraph,
        active_nodes: dict[str, tuple[NamespacedFlowTaskModel, str]],
        flow_id_to_node: dict[str, str],
    ) -> None:
        """Add precondition edges between active tasks.

        External predecessors live in another data product: they are not
        resolved against the local registry, but are surfaced as external
        source nodes with a dotted edge so the dependency stays visible.
        """
        for node_id, (task, flow_id) in active_nodes.items():
            env_scheduling = task.model.for_environment(self._environment)
            trigger = env_scheduling.trigger if env_scheduling else None
            if not isinstance(trigger, FlowTrigger):
                continue
            self._add_adjusted_lineage_edges(
                graph=graph,
                active_nodes=active_nodes,
                flow_id_to_node=flow_id_to_node,
                node_id=node_id,
                flow_id=flow_id,
                trigger=trigger,
                task_namespace=task.namespace,
            )

    def _add_adjusted_lineage_edges(
        self,
        graph: SchedulingGraph,
        active_nodes: dict[str, tuple[NamespacedFlowTaskModel, str]],
        flow_id_to_node: dict[str, str],
        node_id: str,
        flow_id: str,
        trigger: FlowTrigger,
        task_namespace: NldNamespace,
    ) -> None:
        """Add edges from explicit predecessors, or from the automatic lineage.

        A non-empty ``predecessors`` list is a full override: the automatic
        lineage is never derived, and the upstream set is exactly
        ``get_all_predecessors()`` (``predecessors`` + ``additional_predecessors``,
        net of ``excluded_predecessors``). Otherwise the final upstream set is
        derived lineage | get_all_predecessors() (i.e. ``additional_predecessors``,
        net of ``excluded_predecessors``), and a local addition already present
        in the derived lineage is a configuration error.

        A derived predecessor takes the trigger's ``alignment``, a declared one
        its own when it sets one. The same predecessor declared twice with
        different alignments is a configuration error. Each edge also keeps
        the ``states`` of the predecessor's runs that count: ``SUCCESS`` and
        ``WARNING`` for the derived lineage, the declared ones otherwise, in
        declaration order when the predecessor is declared twice.
        """
        is_override = bool(trigger.predecessors)
        derived_ids: set[str] = set()
        if not is_override:
            derived_ids = set(
                self._derive_upstream_node_ids(
                    flow_id=flow_id,
                    flow_id_to_node=flow_id_to_node,
                )
            )
        alignments: dict[str, DependencyAlignment] = {
            derived_id: trigger.alignment for derived_id in derived_ids
        }
        states_by_id: dict[str, list[SchedulingExecutionState]] = {
            derived_id: list(DEFAULT_PRECONDITION_STATES) for derived_id in derived_ids
        }

        addition_ids: set[str] = set()
        for addition in trigger.get_all_predecessors():
            alignment = trigger.get_effective_alignment(addition)
            if addition.external:
                external_id = self._add_external_edge(
                    graph=graph,
                    reference=addition.name,
                    nld_project=addition.nld_project,
                    downstream_node_id=node_id,
                    alignment=alignment,
                    states=addition.states,
                )
                self._record_alignment(
                    alignments,
                    node_id=node_id,
                    predecessor_id=external_id,
                    alignment=alignment,
                )
                continue
            addition_id = self._resolve_task_reference(
                addition.name,
                task_id=node_id,
                task_namespace=task_namespace,
            ).id
            if not is_override and addition_id in derived_ids:
                raise NldSchedulingPredecessorError(
                    f"Task '{node_id}' declares '{addition_id}' in "
                    "additional_predecessors, but it is already part of the "
                    "automatically derived lineage."
                )
            self._record_alignment(
                alignments,
                node_id=node_id,
                predecessor_id=addition_id,
                alignment=alignment,
            )
            known_states = states_by_id.setdefault(addition_id, [])
            known_states.extend(
                state for state in addition.states if state not in known_states
            )
            addition_ids.add(addition_id)

        upstream_ids = addition_ids if is_override else derived_ids | addition_ids
        for upstream_id in upstream_ids:
            if upstream_id in active_nodes and upstream_id != node_id:
                graph.add_edge(
                    upstream_node_id=upstream_id,
                    downstream_node_id=node_id,
                    alignment=alignments[upstream_id],
                    states=states_by_id[upstream_id],
                )
        # Only explicit predecessors can be inactive: derived lineage sees
        # active tasks only. They leave no edge, so they are recorded.
        inactive_ids = sorted(
            upstream_id
            for upstream_id in upstream_ids
            if upstream_id not in active_nodes and upstream_id != node_id
        )
        graph.set_inactive_predecessors(
            node_id,
            predecessor_ids=inactive_ids,
            alignments={
                inactive_id: alignments[inactive_id] for inactive_id in inactive_ids
            },
        )

    @staticmethod
    def _record_alignment(
        alignments: dict[str, DependencyAlignment],
        node_id: str,
        predecessor_id: str,
        alignment: DependencyAlignment,
    ) -> None:
        """Record a predecessor's alignment, refusing a conflicting duplicate.

        Raises:
            NldSchedulingPredecessorError: If the predecessor is already
                recorded with a different alignment.
        """
        known = alignments.get(predecessor_id)
        if known is not None and known != alignment:
            raise NldSchedulingPredecessorError(
                f"Task '{node_id}' declares predecessor '{predecessor_id}' twice "
                f"with different alignments ('{known}' and '{alignment}')."
            )
        alignments[predecessor_id] = alignment

    def _add_external_edge(
        self,
        graph: SchedulingGraph,
        reference: NldEntityReference[FlowTask],
        nld_project: str | None,
        downstream_node_id: str,
        alignment: DependencyAlignment = DependencyAlignment.SAME_PERIOD,
        states: list[SchedulingExecutionState] | None = None,
    ) -> str:
        """Add an external source node and a dotted edge into a local node.

        When ``nld_project`` is set the external predecessor's ``name`` is the
        bare entity name; the source node is qualified by the upstream project.
        Otherwise the (legacy) fully-qualified reference is used as-is.

        Returns:
            The id of the external source node.
        """
        entity_name = reference.entity_name
        if nld_project is not None:
            external_id = f"{nld_project}.{entity_name}"
            namespace = nld_project
        else:
            external_id = str(reference)
            namespace = str(reference.namespace)
        graph.add_external_source(
            node_id=external_id,
            namespace=namespace,
            task_name=entity_name,
        )
        graph.add_edge(
            upstream_node_id=external_id,
            downstream_node_id=downstream_node_id,
            external=True,
            alignment=alignment,
            states=states,
        )
        self._external_sources[external_id] = (nld_project, entity_name)
        return external_id

    def _derive_schedules(self, graph: SchedulingGraph) -> None:
        """Set the calendar and the derived cadence of every node.

        Schedule nodes come first, then external nodes, then flow nodes in
        topological order, so every upstream node is derived before the nodes
        it triggers. In a cycle the flow nodes stay unknown.
        """
        for node_id in graph.local_node_ids():
            attributes = graph.get_node_attributes(node_id)
            if attributes[TRIGGER_KIND_ATTRIBUTE] == "schedule":
                self._derive_schedule_node(
                    graph=graph,
                    node_id=node_id,
                    cron=attributes[CRON_ATTRIBUTE],
                )
        for node_id, (nld_project, entity_name) in sorted(
            self._external_sources.items(),
        ):
            self._derive_external_node(
                graph=graph,
                node_id=node_id,
                nld_project=nld_project,
                entity_name=entity_name,
            )
        if graph.find_cycle() is not None:
            return
        for node_id in graph.topological_node_ids():
            attributes = graph.get_node_attributes(node_id)
            if attributes[TRIGGER_KIND_ATTRIBUTE] == "flow":
                self._derive_flow_node(
                    graph=graph,
                    node_id=node_id,
                )

    def _derive_schedule_node(
        self,
        graph: SchedulingGraph,
        node_id: str,
        cron: str,
    ) -> None:
        """Give a schedule node its cron's calendar, or record its cron error."""
        try:
            parse_portable_cron(cron)
        except NldSchedulingCronError as error:
            graph.set_cron_error(
                node_id,
                message=NldSchedulingCronError(
                    cron=cron,
                    reason=error.reason,
                    task_id=node_id,
                ).message,
            )
            return
        calendar = ScheduleCalendar(
            cron=cron,
            source_task=node_id,
            timezone=self._timezone,
        )
        graph.set_schedule(
            node_id,
            calendar=calendar,
            derived_cadence=calendar.cadence,
        )

    def _derive_external_node(
        self,
        graph: SchedulingGraph,
        node_id: str,
        nld_project: str | None,
        entity_name: str,
    ) -> None:
        """Give an external node the calendar of its task in the upstream graph.

        The node stays unknown, with no calendar, when the upstream project is
        not loaded, the reference names no project, or the task is missing or
        ambiguous in the upstream graph.
        """
        upstream_graph = (
            self._upstream_graphs.get(nld_project) if nld_project is not None else None
        )
        if upstream_graph is None:
            return
        matches = upstream_graph.find_node_ids_by_task_name(entity_name)
        if len(matches) != 1:
            return
        upstream_node_id = matches[0]
        calendar = upstream_graph.get_calendar(upstream_node_id)
        if calendar is not None:
            source_task = calendar.source_task or upstream_node_id
            calendar = calendar.model_copy(
                update={"source_task": f"{nld_project}.{source_task}"},
            )
        graph.set_schedule(
            node_id,
            calendar=calendar,
            derived_cadence=upstream_graph.get_derived_cadence(upstream_node_id),
        )

    @staticmethod
    def _derive_flow_node(graph: SchedulingGraph, node_id: str) -> None:
        """Give a flow node the cadence its rule picks, and its predecessors' calendar.

        The cadence combines the predecessors' cadences under the node's rule,
        a predecessor that is not scheduled counting as on demand. A node that
        runs on its own (neither on demand nor unknown) inherits a calendar
        when every predecessor that runs has one and shares its periods with
        the first of them in id order. That first calendar is inherited as
        is, so its ``source_task`` stays the root the cron comes from. For
        ``all`` this is the rule of a task waiting on every predecessor:
        it is inherited when every predecessor is scheduled and shares it.
        """
        upstream_ids = graph.upstream_node_ids(node_id)
        inactive_ids = graph.get_inactive_predecessors(node_id)
        cadence = combine_cadences(
            [graph.get_derived_cadence(upstream_id) for upstream_id in upstream_ids]
            + [ScheduleCadence.ON_DEMAND] * len(inactive_ids),
            rule=graph.get_rule(node_id) or DependencyRule.ALL,
            min_satisfied=graph.get_min_satisfied(node_id),
        )
        calendar: ScheduleCalendar | None = None
        if cadence not in (ScheduleCadence.ON_DEMAND, ScheduleCadence.UNKNOWN):
            calendars = [
                graph.get_calendar(upstream_id)
                for upstream_id in upstream_ids
                if graph.get_derived_cadence(upstream_id) != ScheduleCadence.ON_DEMAND
            ]
            first = calendars[0] if calendars else None
            if first is not None and all(
                other is not None and other.shares_periods_with(first)
                for other in calendars
            ):
                calendar = first
        graph.set_schedule(
            node_id,
            calendar=calendar,
            derived_cadence=cadence,
        )

    def _derive_upstream_node_ids(
        self,
        flow_id: str,
        flow_id_to_node: dict[str, str],
    ) -> list[str]:
        """Derive upstream task node ids from the flow's predecessors."""
        namespaced_flow = self._flow_by_id.get(flow_id)
        if namespaced_flow is None:
            return []
        upstream_ids: list[str] = []
        for predecessor in namespaced_flow.model.predecessors.values():
            structure_id = str(predecessor.full_path)
            producing_flow_id = self._structure_to_flow_id.get(structure_id)
            if producing_flow_id is None:
                continue
            upstream_node_id = flow_id_to_node.get(producing_flow_id)
            if upstream_node_id is not None:
                upstream_ids.append(upstream_node_id)
        return upstream_ids

    def _build_flow_indexes(self) -> None:
        """Index flows by id and by produced target structure."""
        flow_dict = self._registry.get_data_flow_definition_dict()
        for namespaced_flow in flow_dict.values():
            self._flow_by_id[namespaced_flow.id] = namespaced_flow
        self._structure_to_flow_id.update(
            build_structure_writer_index(flows=flow_dict.values()),
        )

    @staticmethod
    def _build_task_local_id(
        reference: str,
        task_namespace: NldNamespace,
    ) -> str | None:
        """Return the id a bare reference designates in its task's namespace.

        Only a bare reference is read relative to the declaring task, since
        a qualified (``sales.load_customer``) or root-anchored reference
        (``.load_customer``) names its namespace already. A root task needs
        no local id, as the project-wide lookup starts at the root.

        Example:
            >>> SchedulingResolver._build_task_local_id(
            ...     "load_customer",
            ...     task_namespace=NldNamespace("sales"),
            ... )
            'sales.load_customer'
        """
        if "." in reference or task_namespace.is_root:
            return None
        return f"{task_namespace}.{reference}"

    def _resolve_flow_reference(
        self,
        reference: NldEntityReference[DataFlowDefinition],
        task_id: str,
        task_namespace: NldNamespace,
    ) -> NamespacedDataFlowDefinition:
        """Resolve a task's flow reference, the task's namespace first.

        Without this, a bare ``flow: load_customer`` declared in ``sales``
        would bind to a root ``load_customer`` flow, or be rejected as
        ambiguous, although ``sales`` holds a flow of that name.
        """
        local_id = self._build_task_local_id(
            reference,
            task_namespace=task_namespace,
        )
        if local_id is not None and local_id in self._flow_by_id:
            return self._flow_by_id[local_id]
        try:
            return self._registry.get_data_flow_definition(
                entity_key=reference.entity_name,
                namespace=str(reference.namespace),
            )
        except (ValueError, RuntimeError) as error:
            raise NldSchedulingReferenceError(
                f"Task '{task_id}' cannot resolve its flow '{reference}': {error}"
            ) from error

    def _resolve_task_reference(
        self,
        reference: NldEntityReference[FlowTask],
        task_id: str,
        task_namespace: NldNamespace,
    ) -> NamespacedFlowTaskModel:
        """Resolve a predecessor task reference, the task's namespace first."""
        local_id = self._build_task_local_id(
            reference,
            task_namespace=task_namespace,
        )
        if local_id is not None and local_id in self._task_by_id:
            return self._task_by_id[local_id]
        try:
            return self._registry.get_flow_task(
                entity_key=reference.entity_name,
                namespace=str(reference.namespace),
            )
        except (ValueError, RuntimeError) as error:
            raise NldSchedulingReferenceError(
                f"Task '{task_id}' cannot resolve its predecessor "
                f"'{reference}': {error}"
            ) from error
