import datetime

from nld.scheduling.calendar import ScheduleCalendar
from nld.scheduling.models import (
    DependencyAlignment,
    ExpectedRun,
    ExpectedRunDependency,
)
from nld.scheduling.services.graph import EXTERNAL_ATTRIBUTE, SchedulingGraph

# The ticks of one cron in one zone, with the key of the period each serves.
_CalendarTicks = list[tuple[datetime.datetime, str]]


class ExpectedRunPlanner:
    """Plans the runs nld expects of a resolved graph over a time range.

    It is pure: it reads the calendars, the rules and the alignments the
    ``SchedulingResolver`` put on the graph, and needs no backend. A task
    with a calendar gets one expected run per tick of that calendar in the
    half-open range ``[start, end)``: the ticks of its own cron for a
    schedule-triggered task, of the calendar it inherits for a
    flow-triggered one. A task without a calendar gets none: on demand,
    unknown, an invalid cron, or predecessors that share no calendar.

    Each run lists the predecessor runs it depends on, one per edge into
    the task, keyed in the task's own calendar: the same period for
    ``same_period``, the previous one for ``previous_period``, and no period
    for ``since_last_run``. A predecessor that is not scheduled has no run,
    so no run depends on it. The runs are sorted by tick, a task after the
    tasks that trigger it at the same tick.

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
        >>> calendar = ScheduleCalendar(cron="0 2 * * *", timezone="Europe/Paris")
        >>> graph.set_schedule(
        ...     "sales.load",
        ...     calendar=calendar,
        ...     derived_cadence=calendar.cadence,
        ... )
        >>> runs = ExpectedRunPlanner(
        ...     graph,
        ...     start=datetime.datetime.fromisoformat("2026-03-28T00:00+01:00"),
        ...     end=datetime.datetime.fromisoformat("2026-03-30T00:00+02:00"),
        ... ).plan()
        >>> [run.period_key for run in runs]
        ['2026-03-28', '2026-03-29']
        >>> runs[1].tick.isoformat()
        '2026-03-29T03:00:00+02:00'
    """

    def __init__(
        self,
        graph: SchedulingGraph,
        start: datetime.datetime,
        end: datetime.datetime,
    ) -> None:
        """Bind the planner to a resolved graph and an aware time range.

        Raises:
            ValueError: If ``start`` or ``end`` is naive, or ``start`` is not
                before ``end``.
        """
        for name, moment in [("start", start), ("end", end)]:
            if moment.tzinfo is None or moment.utcoffset() is None:
                raise ValueError(f"'{name}' must be timezone-aware, received {moment}")
        if start >= end:
            raise ValueError(f"'start' {start} must be before 'end' {end}")
        self._graph = graph
        self._start = start
        self._end = end

    def plan(self) -> list[ExpectedRun]:
        """Return the expected runs of every local task of the graph."""
        ticks_cache: dict[tuple[str, str], _CalendarTicks] = {}
        runs: list[ExpectedRun] = []
        for node_id in self._graph.local_node_ids():
            runs.extend(
                self._plan_node(
                    node_id,
                    ticks_cache=ticks_cache,
                )
            )
        return self._sort(runs)

    def plan_task(self, node_id: str) -> list[ExpectedRun]:
        """Return the expected runs of one task.

        Raises:
            KeyError: If the node is not in the graph.
        """
        if not self._graph.has_node(node_id):
            raise KeyError(f"Node '{node_id}' not found in the scheduling graph")
        return self._sort(
            self._plan_node(
                node_id,
                ticks_cache={},
            )
        )

    def _plan_node(
        self,
        node_id: str,
        ticks_cache: dict[tuple[str, str], _CalendarTicks],
    ) -> list[ExpectedRun]:
        """Build the expected runs of one node, one per tick of its calendar."""
        calendar = self._graph.get_calendar(node_id)
        if calendar is None:
            return []
        # Flow nodes inherit their root's calendar: one sweep per cron and zone.
        cache_key = (calendar.expression, calendar.timezone)
        if cache_key not in ticks_cache:
            ticks_cache[cache_key] = [
                (tick, calendar.period_key(tick))
                for tick in calendar.ticks_between(
                    self._start,
                    end=self._end,
                )
            ]
        rule = self._graph.get_rule(node_id)
        min_satisfied = self._graph.get_min_satisfied(node_id)
        upstream_ids = self._graph.upstream_node_ids(node_id)
        return [
            ExpectedRun(
                dependencies=[
                    self._build_dependency(
                        node_id,
                        predecessor_id=upstream_id,
                        calendar=calendar,
                        period_key=period_key,
                    )
                    for upstream_id in upstream_ids
                ],
                min_satisfied=min_satisfied,
                period_key=period_key,
                rule=rule,
                task=node_id,
                tick=tick,
            )
            for tick, period_key in ticks_cache[cache_key]
        ]

    def _build_dependency(
        self,
        node_id: str,
        predecessor_id: str,
        calendar: ScheduleCalendar,
        period_key: str,
    ) -> ExpectedRunDependency:
        """Build the dependency of a run on one predecessor, keyed in its calendar."""
        alignment = self._graph.get_predecessor_alignment(
            node_id,
            predecessor_id=predecessor_id,
        )
        dependency_key: str | None = None
        if alignment == DependencyAlignment.SAME_PERIOD:
            dependency_key = period_key
        elif alignment == DependencyAlignment.PREVIOUS_PERIOD:
            dependency_key = calendar.previous_period_key(period_key)
        return ExpectedRunDependency(
            alignment=alignment,
            external=bool(
                self._graph.get_node_attributes(predecessor_id)[EXTERNAL_ATTRIBUTE]
            ),
            period_key=dependency_key,
            task=predecessor_id,
        )

    def _sort(self, runs: list[ExpectedRun]) -> list[ExpectedRun]:
        """Sort runs by tick, then a task after those that trigger it, then id.

        In a cycle there is no topological order, so ties fall back on ids.
        """
        topological_indexes: dict[str, int] = {}
        if self._graph.find_cycle() is None:
            topological_indexes = {
                node_id: index
                for index, node_id in enumerate(self._graph.topological_node_ids())
            }
        return sorted(
            runs,
            key=lambda run: (
                run.tick.astimezone(datetime.UTC),
                topological_indexes.get(run.task, 0),
                run.task,
            ),
        )
