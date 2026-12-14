"""The scheduling of a flow task as the docs describe it.

The docs show what ``nld scheduling info`` and ``nld scheduling validate``
say of a task, read from the same resolved graph: its calendar, its
dependency rule, its cadence and the findings of the validation. These are
pure functions of a resolved graph, so the snapshot stays a function of the
repository. The next expected runs depend on the time as well: they are
planned from the snapshot alone, at build time and again by the live state.
"""

import datetime
import zoneinfo

from nld.docs.models import (
    ISSUE_KIND_SCHEDULING,
    DocsExpectedRun,
    DocsExpectedRunDependency,
    DocsFlowScheduleSummary,
    DocsFlowSummary,
    DocsIssue,
    DocsResolvedPredecessor,
    DocsResolvedSchedule,
    DocsScheduleCalendar,
    DocsTaskNextRuns,
)
from nld.scheduling import (
    DependencyAlignment,
    ExecutionFrequency,
    ScheduleCadence,
    ScheduleCalendar,
    SchedulingCheckName,
    SchedulingGraph,
    SchedulingValidationFinding,
    SchedulingValidator,
    describe_alignment,
    describe_cadence,
    describe_calendar,
    describe_dependency_rule,
)
from nld.scheduling.calendar import is_cadence_below_declared
from nld.scheduling.services.graph import (
    EXTERNAL_ATTRIBUTE,
    TRIGGER_KIND_ATTRIBUTE,
)
from nld.service import NldEntityRegistry

NEXT_RUN_COUNT: int = 5

# Any instant gives the time of day of a daily, weekly or monthly cron.
_LABEL_ANCHOR = datetime.datetime(
    2026,
    1,
    5,
    tzinfo=datetime.UTC,
)
_LABELLED_CADENCES: set[ScheduleCadence] = {
    ScheduleCadence.DAILY,
    ScheduleCadence.WEEKLY,
    ScheduleCadence.MONTHLY,
}
_FLOW_TRIGGER_KIND: str = "flow"


def to_docs_calendar(calendar: ScheduleCalendar | None) -> DocsScheduleCalendar | None:
    """Copy a calendar into the snapshot, with its cron in words.

    Example:
        >>> to_docs_calendar(
        ...     ScheduleCalendar(cron="0 2 * * *", timezone="Europe/Paris"),
        ... ).description
        'At 02:00 every day (Europe/Paris)'
    """
    if calendar is None:
        return None
    return DocsScheduleCalendar(
        cron=calendar.cron,
        timezone=calendar.timezone,
        source_task=calendar.source_task,
        description=calendar.describe(),
    )


def describe_schedule(
    graph: SchedulingGraph,
    node_id: str,
    enabled: bool,
    declared: ExecutionFrequency | None,
    findings: list[SchedulingValidationFinding],
) -> DocsResolvedSchedule:
    """Describe what nld derives from a task's trigger in one environment.

    It reads the graph as ``nld scheduling info`` does: a task that is not in
    the graph (disabled, without trigger) runs on demand, and the rule fields
    are only set for a flow-triggered task.

    Args:
        graph: The environment's graph the ``SchedulingResolver`` resolved.
        node_id: The id of the task.
        enabled: Whether the task is enabled in the environment.
        declared: The frequency the task declares for the environment.
        findings: The findings of the environment's scheduling validation,
            where the explanation of a cadence below the declared one is.

    Returns:
        The calendar, the cadence and the rule of the task, with their texts.
    """
    in_graph = graph.has_node(node_id)
    derived = (
        graph.get_derived_cadence(node_id) if in_graph else ScheduleCadence.ON_DEMAND
    )
    calendar = graph.get_calendar(node_id) if in_graph else None
    trigger_kind = (
        graph.get_node_attributes(node_id)[TRIGGER_KIND_ATTRIBUTE] if in_graph else None
    )
    is_flow = trigger_kind == _FLOW_TRIGGER_KIND
    rule = graph.get_rule(node_id) if is_flow else None
    explanation = next(
        (
            finding.message
            for finding in findings
            if finding.entity == node_id
            and finding.check == SchedulingCheckName.CADENCE_BELOW_DECLARED
        ),
        None,
    )
    return DocsResolvedSchedule(
        calendar=to_docs_calendar(calendar),
        calendar_text=describe_calendar(
            graph,
            node_id=node_id,
            derived=derived,
        ),
        derived_cadence=str(derived),
        cadence_text=describe_cadence(
            derived,
            declared=declared,
        ),
        cadence_below_declared=is_cadence_below_declared(
            derived,
            declared=declared,
        ),
        cadence_explanation=explanation,
        cadence_label=_cadence_label(
            enabled=enabled,
            derived=derived,
            calendar=calendar,
            is_flow=is_flow,
        ),
        rule=str(rule) if rule is not None else None,
        min_satisfied=graph.get_min_satisfied(node_id) if is_flow else None,
        predecessor_count=(
            graph.count_effective_predecessors(node_id) if is_flow else None
        ),
        rule_text=(
            describe_dependency_rule(
                graph,
                node_id=node_id,
            )
            if in_graph
            else None
        ),
    )


def _cadence_label(
    enabled: bool,
    derived: ScheduleCadence,
    calendar: ScheduleCalendar | None,
    is_flow: bool,
) -> str:
    """Say how often a task runs in a few words, as a graph box shows it.

    A daily, weekly or monthly task with a calendar also gives its time of
    day, in its timezone: ``daily · 02:00``, or ``daily · after 02:00`` for a
    task that waits for its predecessors.
    """
    if not enabled:
        return "disabled"
    if derived == ScheduleCadence.ON_DEMAND:
        return "on demand"
    if derived == ScheduleCadence.UNKNOWN:
        return "unknown"
    if calendar is not None and derived in _LABELLED_CADENCES:
        time_of_day = (
            calendar.next_tick(_LABEL_ANCHOR)
            .astimezone(zoneinfo.ZoneInfo(calendar.timezone))
            .strftime("%H:%M")
        )
        if is_flow:
            return f"{derived} · after {time_of_day}"
        return f"{derived} · {time_of_day}"
    return str(derived)


def collect_scheduling_findings(
    graph: SchedulingGraph,
    environment: str,
    registry: NldEntityRegistry,
    timezone: str | None,
    upstream_graphs: dict[str, SchedulingGraph] | None,
) -> list[SchedulingValidationFinding]:
    """Run the checks of ``nld scheduling validate`` on a resolved graph.

    The graph is checked as it is: resolving it again would only raise on a
    cycle, which the docs show rather than stop at.
    """
    return SchedulingValidator(
        environment=environment,
        registry=registry,
        timezone=timezone,
        upstream_graphs=upstream_graphs,
    ).collect_findings(graph=graph)


def describe_predecessor(
    graph: SchedulingGraph,
    task_id: str,
    upstream_id: str,
    flow_id: str | None,
) -> DocsResolvedPredecessor:
    """Describe one upstream task of a task: which of its runs counts, its calendar.

    The alignment is named after the cadence of the task's own calendar:
    ``previous day`` for a daily task.
    """
    alignment = graph.get_predecessor_alignment(
        task_id,
        predecessor_id=upstream_id,
    )
    calendar = graph.get_calendar(task_id)
    return DocsResolvedPredecessor(
        task_id=upstream_id,
        flow_id=flow_id,
        external=bool(graph.get_node_attributes(upstream_id)[EXTERNAL_ATTRIBUTE]),
        alignment=str(alignment),
        alignment_text=describe_alignment(
            alignment,
            cadence=calendar.cadence if calendar is not None else None,
        ),
        calendar=to_docs_calendar(graph.get_calendar(upstream_id)),
    )


def build_scheduling_issues(
    findings: list[SchedulingValidationFinding],
    task_flow_ids: dict[str, str],
) -> list[DocsIssue]:
    """Turn scheduling findings into docs issues, linked to the flow they concern.

    A finding on a task is attached to the flow the task schedules; an
    environment-wide one, such as ``timezone_unset``, to the environment.
    """
    return [
        DocsIssue(
            kind=ISSUE_KIND_SCHEDULING,
            asset=(
                f"flow:{task_flow_ids[finding.entity]}"
                if finding.entity in task_flow_ids
                else f"scheduling:{finding.environment}"
            ),
            message=f"{finding.check} in '{finding.environment}': {finding.message}",
            reference=finding.entity,
        )
        for finding in findings
    ]


def plan_next_runs(
    schedule: DocsFlowScheduleSummary,
    after: datetime.datetime,
    count: int = NEXT_RUN_COUNT,
) -> list[DocsExpectedRun]:
    """Plan the next runs of a task from what the snapshot says of its schedule.

    The runs are those ``ExpectedRunPlanner`` plans over the resolved graph,
    read from the snapshot alone, so the live state can plan them again
    without the registry: one run per tick of the task's calendar strictly
    after ``after``, each keyed by the period it serves. A flow-triggered
    run lists the run of each predecessor it waits for, keyed in the task's
    calendar: the same period for ``same_period``, the previous one for
    ``previous_period``, and none for ``since_last_run``.

    Args:
        schedule: The scheduling of the task in one environment.
        after: The aware instant the runs come after.
        count: How many runs to plan at most.

    Returns:
        The next runs, none for a task that is disabled or has no calendar.

    Example:
        >>> schedule = DocsFlowScheduleSummary(
        ...     environment="prd",
        ...     trigger_kind="schedule",
        ...     resolved=DocsResolvedSchedule(
        ...         calendar=DocsScheduleCalendar(
        ...             cron="0 2 * * *",
        ...             timezone="Europe/Paris",
        ...             description="At 02:00 every day (Europe/Paris)",
        ...         ),
        ...         calendar_text="At 02:00 every day (Europe/Paris)",
        ...         derived_cadence="daily",
        ...         cadence_text="derived: daily, declared: daily",
        ...         cadence_label="daily · 02:00",
        ...     ),
        ... )
        >>> runs = plan_next_runs(
        ...     schedule,
        ...     after=datetime.datetime.fromisoformat("2026-03-28T12:00+01:00"),
        ...     count=1,
        ... )
        >>> runs[0].tick.isoformat(), runs[0].period_key
        ('2026-03-29T03:00:00+02:00', '2026-03-29')
    """
    resolved = schedule.resolved
    if not schedule.enabled or resolved is None or resolved.calendar is None:
        return []
    calendar = _to_calendar(resolved.calendar)
    is_flow = schedule.trigger_kind == _FLOW_TRIGGER_KIND
    runs: list[DocsExpectedRun] = []
    moment = after
    for _ in range(count):
        try:
            tick = calendar.next_tick(moment)
        except ValueError:
            break
        period_key = calendar.period_key(tick)
        runs.append(
            DocsExpectedRun(
                tick=tick,
                period_key=period_key,
                dependencies=(
                    [
                        _plan_dependency(
                            predecessor,
                            calendar=calendar,
                            period_key=period_key,
                        )
                        for predecessor in schedule.resolved_predecessors
                    ]
                    if is_flow
                    else []
                ),
            )
        )
        moment = tick
    return runs


def collect_next_runs(
    flows: list[DocsFlowSummary],
    after: datetime.datetime,
    environment: str | None = None,
    count: int = NEXT_RUN_COUNT,
) -> list[DocsTaskNextRuns]:
    """Plan the next runs of every scheduled task of a snapshot's flows.

    Args:
        flows: The flows of the snapshot, with their schedules.
        after: The aware instant the runs come after.
        environment: The only environment to plan, every one when None.
        count: How many runs to plan per task at most.

    Returns:
        One entry per task with at least one run, sorted by environment,
        flow and task.
    """
    collected: list[DocsTaskNextRuns] = []
    for flow in flows:
        for schedule in flow.schedules:
            if environment is not None and schedule.environment != environment:
                continue
            runs = plan_next_runs(
                schedule,
                after=after,
                count=count,
            )
            if not runs:
                continue
            collected.append(
                DocsTaskNextRuns(
                    environment=schedule.environment,
                    task_id=schedule.task_id or flow.node_id,
                    flow_id=flow.node_id,
                    runs=runs,
                )
            )
    return sorted(
        collected,
        key=lambda entry: (entry.environment, entry.flow_id, entry.task_id),
    )


def _to_calendar(calendar: DocsScheduleCalendar) -> ScheduleCalendar:
    """Rebuild the calendar a snapshot describes."""
    return ScheduleCalendar(
        cron=calendar.cron,
        timezone=calendar.timezone,
        source_task=calendar.source_task,
    )


def _plan_dependency(
    predecessor: DocsResolvedPredecessor,
    calendar: ScheduleCalendar,
    period_key: str,
) -> DocsExpectedRunDependency:
    """Key the predecessor run one run waits for, and when it is expected.

    The key is in the task's calendar, as ``ExpectedRunPlanner`` keys it.
    The tick is that period's tick in the predecessor's own calendar, None
    when it has none or does not serve that period.
    """
    dependency_key: str | None = None
    if predecessor.alignment == DependencyAlignment.SAME_PERIOD:
        dependency_key = period_key
    elif predecessor.alignment == DependencyAlignment.PREVIOUS_PERIOD:
        dependency_key = calendar.previous_period_key(period_key)
    tick: datetime.datetime | None = None
    if dependency_key is not None and predecessor.calendar is not None:
        try:
            tick = _to_calendar(predecessor.calendar).tick_of(dependency_key)
        except ValueError:
            tick = None
    return DocsExpectedRunDependency(
        task_id=predecessor.task_id,
        flow_id=predecessor.flow_id,
        alignment=predecessor.alignment,
        period_key=dependency_key,
        tick=tick,
        external=predecessor.external,
    )
