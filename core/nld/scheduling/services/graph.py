from typing import Any

import networkx as nx

from nld.scheduling.calendar import ScheduleCadence, ScheduleCalendar
from nld.scheduling.models import (
    DEFAULT_PRECONDITION_STATES,
    DependencyAlignment,
    DependencyRule,
    ExecutionFrequency,
    SchedulingExecutionState,
)

TRIGGER_KIND_ATTRIBUTE = "trigger_kind"
CRON_ATTRIBUTE = "cron"
NAMESPACE_ATTRIBUTE = "namespace"
TASK_NAME_ATTRIBUTE = "task_name"
PARAMS_ATTRIBUTE = "params"
EXTERNAL_ATTRIBUTE = "external"
FREQUENCY_ATTRIBUTE = "frequency"
CALENDAR_ATTRIBUTE = "calendar"
CRON_ERROR_ATTRIBUTE = "cron_error"
DERIVED_CADENCE_ATTRIBUTE = "derived_cadence"
INACTIVE_PREDECESSORS_ATTRIBUTE = "inactive_predecessors"
RULE_ATTRIBUTE = "rule"
MIN_SATISFIED_ATTRIBUTE = "min_satisfied"
ALIGNMENT_ATTRIBUTE = "alignment"
INACTIVE_ALIGNMENTS_ATTRIBUTE = "inactive_predecessor_alignments"
FLOW_ID_ATTRIBUTE = "flow_id"
STATES_ATTRIBUTE = "states"

EXTERNAL_TRIGGER_KIND = "external"


def build_scheduling_node_id(namespace: str, task_name: str) -> str:
    """Build a scheduling node id from a namespace and a task name."""
    if not namespace or namespace == ".":
        return task_name
    return f"{namespace}.{task_name}"


class SchedulingGraph:
    """Directed graph of an environment's scheduled tasks.

    Nodes are FlowTask entities active in a single environment. Each node
    carries its trigger kind (``schedule`` or ``flow``), its declared execution
    frequency and, for schedule triggers, its cron. Edges link an upstream task
    to a downstream task that is triggered by it (``upstream -> downstream``).

    Once resolved, each node also carries what nld derives from the triggers:
    its ``calendar`` (the cron, the timezone and the schedule-triggered task
    the cron comes from, inherited by a flow-triggered task whose predecessors
    share one) and its ``derived_cadence``, the cadence it actually runs at,
    which ``nld scheduling validate`` compares with the declared frequency.
    A schedule node whose cron is outside the portable subset carries the
    ``cron_error`` instead of a calendar.

    A flow node also carries its dependency ``rule`` (``all``, ``any`` or
    ``at_least`` with its ``min_satisfied``), and each edge into it the
    effective ``alignment`` of that predecessor: which of its runs counts.
    The predecessors that are not scheduled leave no edge, so the node
    records their alignment next to their ids. A local node also keeps the
    id of the flow it schedules, and each edge the ``states`` of the
    predecessor's runs that count, so a run can find the period it serves
    from the runs its predecessors recorded.

    Example:
        >>> graph = SchedulingGraph()
        >>> graph.add_task(
        ...     node_id="sales.load_customer",
        ...     namespace="sales",
        ...     task_name="load_customer",
        ...     trigger_kind="schedule",
        ...     cron="0 2 * * *",
        ... )
        'sales.load_customer'
        >>> graph.get_derived_cadence("sales.load_customer")
        <ScheduleCadence.UNKNOWN: 'unknown'>
    """

    def __init__(self) -> None:
        self._digraph = nx.DiGraph()

    def add_task(
        self,
        node_id: str,
        namespace: str,
        task_name: str,
        trigger_kind: str,
        cron: str | None = None,
        params: dict[str, Any] | None = None,
        external: bool = False,
        frequency: ExecutionFrequency | None = None,
        rule: DependencyRule | None = None,
        min_satisfied: int | None = None,
        flow_id: str | None = None,
    ) -> str:
        """Add a scheduled task node and return its id.

        ``external`` marks a node that lives in another data product (an
        upstream source referenced by a cross-product predecessor). ``rule``
        and ``min_satisfied`` are the dependency rule of a flow-triggered
        task, None for the other nodes. ``flow_id`` is the id of the flow
        the task schedules, None for an external node.
        """
        self._digraph.add_node(
            node_id,
            **{
                NAMESPACE_ATTRIBUTE: namespace,
                TASK_NAME_ATTRIBUTE: task_name,
                TRIGGER_KIND_ATTRIBUTE: trigger_kind,
                CRON_ATTRIBUTE: cron,
                PARAMS_ATTRIBUTE: params or {},
                EXTERNAL_ATTRIBUTE: external,
                FREQUENCY_ATTRIBUTE: frequency,
                CALENDAR_ATTRIBUTE: None,
                CRON_ERROR_ATTRIBUTE: None,
                DERIVED_CADENCE_ATTRIBUTE: ScheduleCadence.UNKNOWN,
                INACTIVE_PREDECESSORS_ATTRIBUTE: [],
                RULE_ATTRIBUTE: rule,
                MIN_SATISFIED_ATTRIBUTE: min_satisfied,
                INACTIVE_ALIGNMENTS_ATTRIBUTE: {},
                FLOW_ID_ATTRIBUTE: flow_id,
            },
        )
        return node_id

    def add_external_source(self, node_id: str, namespace: str, task_name: str) -> str:
        """Add (idempotently) an external upstream source node."""
        return self.add_task(
            node_id=node_id,
            namespace=namespace,
            task_name=task_name,
            trigger_kind=EXTERNAL_TRIGGER_KIND,
            external=True,
        )

    def add_edge(
        self,
        upstream_node_id: str,
        downstream_node_id: str,
        external: bool = False,
        alignment: DependencyAlignment = DependencyAlignment.SAME_PERIOD,
        states: list[SchedulingExecutionState] | None = None,
    ) -> None:
        """Add a trigger edge from an upstream task to a downstream task.

        ``external`` marks an edge whose upstream is in another data product,
        ``alignment`` says which run of the upstream task counts, and
        ``states`` the states that run must end in (``SUCCESS`` and
        ``WARNING`` when None).
        """
        self._digraph.add_edge(
            upstream_node_id,
            downstream_node_id,
            **{
                EXTERNAL_ATTRIBUTE: external,
                ALIGNMENT_ATTRIBUTE: alignment,
                STATES_ATTRIBUTE: list(
                    states if states is not None else DEFAULT_PRECONDITION_STATES,
                ),
            },
        )

    @property
    def node_ids(self) -> list[str]:
        """Return all node ids."""
        return list(self._digraph.nodes)

    def has_node(self, node_id: str) -> bool:
        """Whether a node id exists in the graph."""
        return node_id in self._digraph

    def has_task(self, namespace: str, task_name: str) -> bool:
        """Whether a task is part of this environment's scheduling graph."""
        node_id = build_scheduling_node_id(
            namespace=namespace,
            task_name=task_name,
        )
        return node_id in self._digraph

    def find_node_ids_by_task_name(self, task_name: str) -> list[str]:
        """Return the ids of local (non-external) nodes with this task name.

        Lets callers filter by ``--task-name`` without knowing the namespace.
        """
        return sorted(
            node_id
            for node_id in self._digraph.nodes
            if self._digraph.nodes[node_id][TASK_NAME_ATTRIBUTE] == task_name
            and not self._digraph.nodes[node_id][EXTERNAL_ATTRIBUTE]
        )

    def find_node_ids_by_flow_id(self, flow_id: str) -> list[str]:
        """Return the ids of the local nodes that schedule a flow.

        Several active tasks can schedule the same flow in one environment,
        so the result is a sorted list.

        Example:
            >>> graph = SchedulingGraph()
            >>> graph.add_task(
            ...     node_id="sales.load_orders_task",
            ...     namespace="sales",
            ...     task_name="load_orders_task",
            ...     trigger_kind="schedule",
            ...     cron="0 2 * * *",
            ...     flow_id="sales.load_orders",
            ... )
            'sales.load_orders_task'
            >>> graph.find_node_ids_by_flow_id("sales.load_orders")
            ['sales.load_orders_task']
        """
        return sorted(
            node_id
            for node_id in self._digraph.nodes
            if self._digraph.nodes[node_id][FLOW_ID_ATTRIBUTE] == flow_id
            and not self._digraph.nodes[node_id][EXTERNAL_ATTRIBUTE]
        )

    def get_flow_id(self, node_id: str) -> str | None:
        """Return the id of the flow a node schedules, None for an external node.

        Raises:
            KeyError: If the node is not in the graph.
        """
        flow_id: str | None = self._get_node(node_id)[FLOW_ID_ATTRIBUTE]
        return flow_id

    def get_trigger_kind(self, node_id: str) -> str:
        """Return the trigger kind of a node: ``schedule``, ``flow`` or ``external``.

        Raises:
            KeyError: If the node is not in the graph.
        """
        trigger_kind: str = self._get_node(node_id)[TRIGGER_KIND_ATTRIBUTE]
        return trigger_kind

    def is_schedule_root(self, namespace: str, task_name: str) -> bool:
        """Whether a task is present and schedule-triggered (a DAG root)."""
        node_id = build_scheduling_node_id(
            namespace=namespace,
            task_name=task_name,
        )
        if node_id not in self._digraph:
            return False
        return bool(self._digraph.nodes[node_id][TRIGGER_KIND_ATTRIBUTE] == "schedule")

    def get_node_attributes(self, node_id: str) -> dict[str, Any]:
        """Return a copy of a node's attributes."""
        if node_id not in self._digraph:
            raise KeyError(f"Node '{node_id}' not found in the scheduling graph")
        return dict(self._digraph.nodes[node_id])

    def get_frequency(self, node_id: str) -> ExecutionFrequency | None:
        """Return the declared execution frequency of a node, if any."""
        attributes = self.get_node_attributes(node_id=node_id)
        frequency: ExecutionFrequency | None = attributes[FREQUENCY_ATTRIBUTE]
        return frequency

    def set_schedule(
        self,
        node_id: str,
        calendar: ScheduleCalendar | None,
        derived_cadence: ScheduleCadence,
    ) -> None:
        """Record the calendar and the derived cadence of a node.

        Raises:
            KeyError: If the node is not in the graph.
        """
        node = self._get_node(node_id)
        node[CALENDAR_ATTRIBUTE] = calendar
        node[DERIVED_CADENCE_ATTRIBUTE] = derived_cadence

    def get_calendar(self, node_id: str) -> ScheduleCalendar | None:
        """Return the calendar of a node, None when it has none.

        Raises:
            KeyError: If the node is not in the graph.
        """
        calendar: ScheduleCalendar | None = self._get_node(node_id)[CALENDAR_ATTRIBUTE]
        return calendar

    def get_derived_cadence(self, node_id: str) -> ScheduleCadence:
        """Return the cadence nld derives for a node.

        Raises:
            KeyError: If the node is not in the graph.
        """
        cadence: ScheduleCadence = self._get_node(node_id)[DERIVED_CADENCE_ATTRIBUTE]
        return cadence

    def set_cron_error(self, node_id: str, message: str) -> None:
        """Record why the cron of a schedule node is outside the portable subset.

        Raises:
            KeyError: If the node is not in the graph.
        """
        self._get_node(node_id)[CRON_ERROR_ATTRIBUTE] = message

    def get_cron_error(self, node_id: str) -> str | None:
        """Return the cron error of a node, None when its cron is portable.

        Raises:
            KeyError: If the node is not in the graph.
        """
        message: str | None = self._get_node(node_id)[CRON_ERROR_ATTRIBUTE]
        return message

    def set_inactive_predecessors(
        self,
        node_id: str,
        predecessor_ids: list[str],
        alignments: dict[str, DependencyAlignment] | None = None,
    ) -> None:
        """Record the predecessors a node waits on that are not scheduled.

        Such a predecessor has no node, so it leaves no edge: without this
        record the node would look as if it ran at its other predecessors'
        cadence, while it actually never runs on its own. ``alignments``
        gives the alignment of each of them, ``same_period`` when missing.

        Raises:
            KeyError: If the node is not in the graph.
        """
        node = self._get_node(node_id)
        node[INACTIVE_PREDECESSORS_ATTRIBUTE] = list(predecessor_ids)
        node[INACTIVE_ALIGNMENTS_ATTRIBUTE] = {
            predecessor_id: (alignments or {}).get(
                predecessor_id,
                DependencyAlignment.SAME_PERIOD,
            )
            for predecessor_id in predecessor_ids
        }

    def get_inactive_predecessors(self, node_id: str) -> list[str]:
        """Return the ids of the unscheduled predecessors a node waits on.

        Raises:
            KeyError: If the node is not in the graph.
        """
        predecessor_ids: list[str] = self._get_node(node_id)[
            INACTIVE_PREDECESSORS_ATTRIBUTE
        ]
        return list(predecessor_ids)

    def get_rule(self, node_id: str) -> DependencyRule | None:
        """Return the dependency rule of a node, None unless flow-triggered.

        Raises:
            KeyError: If the node is not in the graph.

        Example:
            >>> graph = SchedulingGraph()
            >>> graph.add_task(
            ...     node_id="sales.report",
            ...     namespace="sales",
            ...     task_name="report",
            ...     trigger_kind="flow",
            ...     rule=DependencyRule.ANY,
            ... )
            'sales.report'
            >>> graph.get_rule("sales.report")
            <DependencyRule.ANY: 'any'>
        """
        rule: DependencyRule | None = self._get_node(node_id)[RULE_ATTRIBUTE]
        return rule

    def get_min_satisfied(self, node_id: str) -> int | None:
        """Return the count an ``at_least`` rule asks for, None otherwise.

        Raises:
            KeyError: If the node is not in the graph.

        Example:
            >>> graph = SchedulingGraph()
            >>> graph.add_task(
            ...     node_id="sales.report",
            ...     namespace="sales",
            ...     task_name="report",
            ...     trigger_kind="flow",
            ...     rule=DependencyRule.AT_LEAST,
            ...     min_satisfied=2,
            ... )
            'sales.report'
            >>> graph.get_min_satisfied("sales.report")
            2
        """
        min_satisfied: int | None = self._get_node(node_id)[MIN_SATISFIED_ATTRIBUTE]
        return min_satisfied

    def get_predecessor_alignment(
        self,
        node_id: str,
        predecessor_id: str,
    ) -> DependencyAlignment:
        """Return which run of a predecessor a node depends on.

        The alignment is the one of the edge ``predecessor_id -> node_id``,
        or the one recorded for a predecessor that is not scheduled.

        Raises:
            KeyError: If the node is not in the graph, or ``predecessor_id``
                is not one of its predecessors.

        Example:
            >>> graph = SchedulingGraph()
            >>> for task_name in ["load", "report"]:
            ...     _ = graph.add_task(
            ...         node_id=f"sales.{task_name}",
            ...         namespace="sales",
            ...         task_name=task_name,
            ...         trigger_kind="flow",
            ...     )
            >>> graph.add_edge(
            ...     upstream_node_id="sales.load",
            ...     downstream_node_id="sales.report",
            ...     alignment=DependencyAlignment.PREVIOUS_PERIOD,
            ... )
            >>> graph.get_predecessor_alignment(
            ...     "sales.report",
            ...     predecessor_id="sales.load",
            ... )
            <DependencyAlignment.PREVIOUS_PERIOD: 'previous_period'>
        """
        node = self._get_node(node_id)
        has_edge = self._digraph.has_edge(  # type: ignore[no-untyped-call]
            predecessor_id,
            v=node_id,
        )
        if has_edge:
            alignment: DependencyAlignment = self._digraph.edges[
                predecessor_id,
                node_id,
            ][ALIGNMENT_ATTRIBUTE]
            return alignment
        inactive_alignments: dict[str, DependencyAlignment] = node[
            INACTIVE_ALIGNMENTS_ATTRIBUTE
        ]
        if predecessor_id in inactive_alignments:
            return inactive_alignments[predecessor_id]
        raise KeyError(
            f"'{predecessor_id}' is not a predecessor of '{node_id}' in the "
            "scheduling graph"
        )

    def get_predecessor_states(
        self,
        node_id: str,
        predecessor_id: str,
    ) -> list[SchedulingExecutionState]:
        """Return the states a predecessor's run must end in to count.

        They are the ``states`` of the edge ``predecessor_id -> node_id``:
        the declared ones for a declared predecessor, ``SUCCESS`` and
        ``WARNING`` for the derived lineage.

        Raises:
            KeyError: If there is no edge from ``predecessor_id`` to
                ``node_id``.

        Example:
            >>> graph = SchedulingGraph()
            >>> for task_name in ["load", "report"]:
            ...     _ = graph.add_task(
            ...         node_id=f"sales.{task_name}",
            ...         namespace="sales",
            ...         task_name=task_name,
            ...         trigger_kind="flow",
            ...     )
            >>> graph.add_edge(
            ...     upstream_node_id="sales.load",
            ...     downstream_node_id="sales.report",
            ...     states=["SUCCESS", "WARNING", "FAILED"],
            ... )
            >>> graph.get_predecessor_states(
            ...     "sales.report",
            ...     predecessor_id="sales.load",
            ... )
            ['SUCCESS', 'WARNING', 'FAILED']
        """
        has_edge = self._digraph.has_edge(  # type: ignore[no-untyped-call]
            predecessor_id,
            v=node_id,
        )
        if not has_edge:
            raise KeyError(
                f"'{predecessor_id}' is not a scheduled predecessor of "
                f"'{node_id}' in the scheduling graph"
            )
        states: list[SchedulingExecutionState] = self._digraph.edges[
            predecessor_id,
            node_id,
        ][STATES_ATTRIBUTE]
        return list(states)

    def count_effective_predecessors(self, node_id: str) -> int:
        """Return how many predecessors a node waits on, scheduled or not.

        The edges into the node, local and external, plus its predecessors
        that are not scheduled: the count bounding ``min_satisfied``.

        Raises:
            KeyError: If the node is not in the graph.

        Example:
            >>> graph = SchedulingGraph()
            >>> graph.add_task(
            ...     node_id="sales.report",
            ...     namespace="sales",
            ...     task_name="report",
            ...     trigger_kind="flow",
            ... )
            'sales.report'
            >>> graph.set_inactive_predecessors(
            ...     "sales.report",
            ...     predecessor_ids=["sales.paused"],
            ... )
            >>> graph.count_effective_predecessors("sales.report")
            1
        """
        return len(self.upstream_node_ids(node_id)) + len(
            self.get_inactive_predecessors(node_id)
        )

    def topological_node_ids(self) -> list[str]:
        """Return every node id, each after its upstream nodes, ties sorted by id.

        Raises:
            networkx.NetworkXUnfeasible: If the graph has a cycle.
        """
        return list(nx.lexicographical_topological_sort(self._digraph))

    def local_node_ids(self) -> list[str]:
        """Return the sorted ids of the nodes owned by this data product."""
        return sorted(
            node_id
            for node_id in self._digraph.nodes
            if not self._digraph.nodes[node_id][EXTERNAL_ATTRIBUTE]
        )

    def upstream_node_ids(self, node_id: str) -> list[str]:
        """Return the sorted ids of the nodes directly triggering a node."""
        if node_id not in self._digraph:
            raise KeyError(f"Node '{node_id}' not found in the scheduling graph")
        return sorted(self._digraph.predecessors(node_id))  # type: ignore[no-untyped-call]

    def find_cycle(self) -> list[str] | None:
        """Return the node ids forming a cycle, or None when the graph is acyclic."""
        try:
            cycle_edges = nx.find_cycle(self._digraph, orientation="original")
        except nx.NetworkXNoCycle:
            return None
        cycle_nodes = [edge[0] for edge in cycle_edges]
        cycle_nodes.append(cycle_edges[0][0])
        return cycle_nodes

    def get_lineage_subgraph(
        self,
        node_id: str,
        upstream: bool = True,
        downstream: bool = True,
    ) -> "SchedulingGraph":
        """Return a subgraph with the lineage of a node."""
        if node_id not in self._digraph:
            raise KeyError(f"Node '{node_id}' not found in the scheduling graph")
        lineage_nodes: set[str] = {node_id}
        if upstream:
            lineage_nodes |= nx.ancestors(self._digraph, source=node_id)  # type: ignore[no-untyped-call]
        if downstream:
            lineage_nodes |= nx.descendants(self._digraph, source=node_id)  # type: ignore[no-untyped-call]
        subgraph = SchedulingGraph()
        subgraph._digraph = self._digraph.subgraph(lineage_nodes).copy()  # type: ignore[no-untyped-call]
        return subgraph

    def serialize_nodes(self) -> list[dict[str, Any]]:
        """Serialize nodes to a sorted list of dicts."""
        nodes = []
        for node_id in sorted(self._digraph.nodes):
            data = self._digraph.nodes[node_id]
            nodes.append(
                {
                    "id": node_id,
                    "namespace": data[NAMESPACE_ATTRIBUTE],
                    "task_name": data[TASK_NAME_ATTRIBUTE],
                    "trigger_kind": data[TRIGGER_KIND_ATTRIBUTE],
                    "cron": data[CRON_ATTRIBUTE],
                    "frequency": self._serialize_frequency(data[FREQUENCY_ATTRIBUTE]),
                    "params": data[PARAMS_ATTRIBUTE],
                    "external": data[EXTERNAL_ATTRIBUTE],
                    "calendar": self._serialize_calendar(data[CALENDAR_ATTRIBUTE]),
                    "derived_cadence": str(data[DERIVED_CADENCE_ATTRIBUTE]),
                    "rule": self._serialize_rule(data[RULE_ATTRIBUTE]),
                    "min_satisfied": data[MIN_SATISFIED_ATTRIBUTE],
                }
            )
        return nodes

    def serialize_edges(self) -> list[dict[str, Any]]:
        """Serialize edges to a sorted list of dicts."""
        edges = [
            {
                "source": source,
                "target": target,
                "external": data.get(EXTERNAL_ATTRIBUTE, False),
                "alignment": str(data[ALIGNMENT_ATTRIBUTE]),
            }
            for source, target, data in self._digraph.edges(data=True)
        ]
        return sorted(edges, key=lambda edge: (edge["source"], edge["target"]))

    def serialize_mermaid(self) -> str:
        """Serialize the graph to a Mermaid flowchart string.

        External source nodes are coloured via the ``external`` class and the
        edges that link them use a dotted style (``-.->``) to distinguish a
        cross-product dependency from an in-product one.
        """
        lines = ["flowchart TD"]
        lines.append(
            "    classDef external fill:#ffe0b2,stroke:#e65100,stroke-dasharray:4 3;"
        )
        external_ids: list[str] = []
        for node_id in sorted(self._digraph.nodes):
            data = self._digraph.nodes[node_id]
            kind = data[TRIGGER_KIND_ATTRIBUTE]
            cron = data[CRON_ATTRIBUTE]
            frequency = data[FREQUENCY_ATTRIBUTE]
            label = f"{node_id}<br/>{kind}"
            if cron:
                label = f"{label}<br/>{cron}"
            if frequency:
                label = f"{label}<br/>{frequency}"
            mermaid_id = self._mermaid_id(node_id)
            lines.append(f'    {mermaid_id}["{label}"]')
            if data[EXTERNAL_ATTRIBUTE]:
                external_ids.append(mermaid_id)
        for source, target, data in sorted(
            self._digraph.edges(data=True),
            key=lambda edge: (edge[0], edge[1]),
        ):
            arrow = "-.->" if data.get(EXTERNAL_ATTRIBUTE, False) else "-->"
            lines.append(
                f"    {self._mermaid_id(source)} {arrow} {self._mermaid_id(target)}"
            )
        for mermaid_id in external_ids:
            lines.append(f"    class {mermaid_id} external;")
        return "\n".join(lines)

    def _get_node(self, node_id: str) -> dict[str, Any]:
        """Return the live attribute dict of a node, raising when unknown."""
        if node_id not in self._digraph:
            raise KeyError(f"Node '{node_id}' not found in the scheduling graph")
        node: dict[str, Any] = self._digraph.nodes[node_id]
        return node

    @staticmethod
    def _serialize_calendar(
        calendar: ScheduleCalendar | None,
    ) -> dict[str, Any] | None:
        """Serialize a calendar to a plain dict."""
        return calendar.model_dump() if calendar is not None else None

    @staticmethod
    def _mermaid_id(node_id: str) -> str:
        """Build a Mermaid-safe node identifier."""
        return node_id.replace(".", "_").replace("-", "_")

    @staticmethod
    def _serialize_frequency(frequency: ExecutionFrequency | None) -> str | None:
        """Serialize a frequency to its plain string value."""
        return str(frequency) if frequency is not None else None

    @staticmethod
    def _serialize_rule(rule: DependencyRule | None) -> str | None:
        """Serialize a dependency rule to its plain string value."""
        return str(rule) if rule is not None else None
