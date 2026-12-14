from nld.scheduling.calendar import ScheduleCadence
from nld.scheduling.models import (
    DependencyAlignment,
    DependencyRule,
    ExecutionFrequency,
)
from nld.scheduling.services.graph import TRIGGER_KIND_ATTRIBUTE, SchedulingGraph

_PERIOD_WORDS: dict[ScheduleCadence, str] = {
    ScheduleCadence.DAILY: "day",
    ScheduleCadence.WEEKLY: "week",
    ScheduleCadence.MONTHLY: "month",
}
_DEFAULT_PERIOD_WORD = "period"


def describe_alignment(
    alignment: DependencyAlignment,
    cadence: ScheduleCadence | None,
) -> str:
    """Describe an alignment in words, the period named after a cadence.

    Args:
        alignment: Which run of the predecessor counts.
        cadence: The cadence of the task's calendar, None when it has none.

    Returns:
        ``same day`` or ``previous week`` for a daily, weekly or monthly
        cadence, ``same period`` otherwise, and ``since its last run``.

    Example:
        >>> describe_alignment(
        ...     DependencyAlignment.PREVIOUS_PERIOD,
        ...     cadence=ScheduleCadence.DAILY,
        ... )
        'previous day'
        >>> describe_alignment(
        ...     DependencyAlignment.SAME_PERIOD,
        ...     cadence=None,
        ... )
        'same period'
    """
    word = (
        _PERIOD_WORDS.get(cadence, _DEFAULT_PERIOD_WORD)
        if cadence is not None
        else _DEFAULT_PERIOD_WORD
    )
    if alignment == DependencyAlignment.SAME_PERIOD:
        return f"same {word}"
    if alignment == DependencyAlignment.PREVIOUS_PERIOD:
        return f"previous {word}"
    return "since its last run"


def describe_dependency_rule(graph: SchedulingGraph, node_id: str) -> str | None:
    """Describe in words which predecessor runs a flow-triggered task waits for.

    The head says how many predecessors the rule waits for, counted with
    those that are not scheduled, and the tail which of their runs: one
    alignment for all of them, or each alignment with its predecessors. The
    period is named after the task's calendar: ``day``, ``week`` or
    ``month``, else ``period``.

    Args:
        graph: A graph the ``SchedulingResolver`` resolved.
        node_id: The id of the task.

    Returns:
        The wording, or None for a task that is not flow-triggered.

    Raises:
        KeyError: If the node is not in the graph.

    Example:
        >>> graph = SchedulingGraph()
        >>> for task_name in ["load_customer", "load_orders", "report"]:
        ...     _ = graph.add_task(
        ...         node_id=f"sales.{task_name}",
        ...         namespace="sales",
        ...         task_name=task_name,
        ...         trigger_kind="flow",
        ...         rule=DependencyRule.ANY,
        ...     )
        >>> for upstream_id in ["sales.load_customer", "sales.load_orders"]:
        ...     graph.add_edge(
        ...         upstream_node_id=upstream_id,
        ...         downstream_node_id="sales.report",
        ...     )
        >>> describe_dependency_rule(graph, node_id="sales.report")
        'after any of 2 predecessors, same period'
    """
    rule = graph.get_rule(node_id)
    if rule is None:
        return None
    predecessor_ids = sorted(
        graph.upstream_node_ids(node_id) + graph.get_inactive_predecessors(node_id)
    )
    if not predecessor_ids:
        return "no predecessor: it never runs on its own"
    calendar = graph.get_calendar(node_id)
    cadence = calendar.cadence if calendar is not None else None
    head = _describe_head(
        rule,
        predecessor_ids=predecessor_ids,
        min_satisfied=graph.get_min_satisfied(node_id),
    )
    groups: dict[DependencyAlignment, list[str]] = {}
    for alignment in DependencyAlignment:
        aligned_ids = [
            predecessor_id
            for predecessor_id in predecessor_ids
            if graph.get_predecessor_alignment(
                node_id,
                predecessor_id=predecessor_id,
            )
            == alignment
        ]
        if aligned_ids:
            groups[alignment] = aligned_ids
    if len(groups) == 1:
        alignment = next(iter(groups))
        described = describe_alignment(
            alignment,
            cadence=cadence,
        )
        if alignment == DependencyAlignment.PREVIOUS_PERIOD:
            return f"{head} of the {described}"
        return f"{head}, {described}"
    described_groups: list[str] = []
    for alignment, aligned_ids in groups.items():
        described = describe_alignment(
            alignment,
            cadence=cadence,
        )
        described_groups.append(f"{described} for {', '.join(aligned_ids)}")
    return f"{head}: {'; '.join(described_groups)}"


def describe_calendar(
    graph: SchedulingGraph,
    node_id: str,
    derived: ScheduleCadence,
) -> str:
    """Describe the calendar of a node, or why it has none.

    This is the calendar line of ``nld scheduling info``: the cron in words
    with its timezone, said to be inherited for a flow-triggered task, else
    the reason the task has no calendar.

    Args:
        graph: A graph the ``SchedulingResolver`` resolved.
        node_id: The id of the task, scheduled in the graph or not.
        derived: The cadence nld derives for the task, ``on_demand`` for a
            task that is not in the graph.

    Returns:
        The calendar in words, or ``none (on demand)``, ``unknown``, the cron
        error, or ``none (predecessors share no calendar)``.

    Example:
        >>> graph = SchedulingGraph()
        >>> graph.add_task(
        ...     node_id="sales.load",
        ...     namespace="sales",
        ...     task_name="load",
        ...     trigger_kind="schedule",
        ...     cron="0 2 * * *",
        ... )
        'sales.load'
        >>> describe_calendar(
        ...     graph,
        ...     node_id="sales.report",
        ...     derived=ScheduleCadence.ON_DEMAND,
        ... )
        'none (on demand)'
    """
    if not graph.has_node(node_id):
        return "none (on demand)"
    cron_error = graph.get_cron_error(node_id)
    if cron_error is not None:
        return f"invalid cron: {cron_error}"
    calendar = graph.get_calendar(node_id)
    if calendar is not None:
        if graph.get_node_attributes(node_id)[TRIGGER_KIND_ATTRIBUTE] == "flow":
            return f"inherited from {calendar.source_task}: {calendar.describe()}"
        return calendar.describe()
    if derived == ScheduleCadence.ON_DEMAND:
        return "none (on demand)"
    if derived == ScheduleCadence.UNKNOWN:
        return "unknown"
    return "none (predecessors share no calendar)"


def describe_cadence(
    derived: ScheduleCadence,
    declared: ExecutionFrequency | None,
) -> str:
    """Put the derived cadence of a task next to the frequency it declares.

    Example:
        >>> describe_cadence(
        ...     ScheduleCadence.DAILY,
        ...     declared=None,
        ... )
        'derived: daily, declared: (not set)'
    """
    return f"derived: {derived}, declared: {declared if declared else '(not set)'}"


def _describe_head(
    rule: DependencyRule,
    predecessor_ids: list[str],
    min_satisfied: int | None,
) -> str:
    """Say how many of its predecessors a task waits for, or which one."""
    count = len(predecessor_ids)
    if (
        count == 1
        and rule.required_count(
            1,
            min_satisfied=min_satisfied,
        )
        == 1
    ):
        return f"after {predecessor_ids[0]}"
    if rule == DependencyRule.ALL:
        return f"after all {count} predecessors"
    if rule == DependencyRule.ANY:
        return f"after any of {count} predecessors"
    return f"after at least {min_satisfied} of {count} predecessors"
