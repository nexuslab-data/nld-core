import datetime
import zoneinfo

from nld.pydantic import NldBaseModel
from nld.scheduling.calendar import ScheduleCadence, ScheduleCalendar
from nld.scheduling.models import (
    DependencyAlignment,
    DependencyRule,
    ExecutionFrequency,
    SchedulingExecutionState,
)
from nld.scheduling.scheduling_exceptions import NldExecutionPeriodError
from nld.scheduling.services.graph import EXTERNAL_TRIGGER_KIND, SchedulingGraph
from nld.scheduling.services.resolver import DEFAULT_SCHEDULING_TIMEZONE
from nld.utils import NldStrEnum, PeriodCalendar, PeriodGranularity

PERIOD_RANGE_SEPARATOR = ".."

_ONE_MICROSECOND = datetime.timedelta(microseconds=1)
_CONSTRAINING_ALIGNMENTS = (
    DependencyAlignment.SAME_PERIOD,
    DependencyAlignment.PREVIOUS_PERIOD,
)
_FREQUENCY_GRANULARITIES: dict[ExecutionFrequency, PeriodGranularity] = {
    ExecutionFrequency.DAILY: PeriodGranularity.DAY,
    ExecutionFrequency.WEEKLY: PeriodGranularity.WEEK,
    ExecutionFrequency.MONTHLY: PeriodGranularity.MONTH,
}
_CADENCE_KEY_FORMATS: dict[ScheduleCadence, str] = {
    ScheduleCadence.DAILY: "a date, YYYY-MM-DD (e.g. 2026-12-13)",
    ScheduleCadence.WEEKLY: "an ISO week, YYYY-Www (e.g. 2026-W50)",
    ScheduleCadence.MONTHLY: "a month, YYYY-MM (e.g. 2026-12)",
}
_GRANULARITY_KEY_FORMATS: dict[PeriodGranularity, str] = {
    PeriodGranularity.DAY: _CADENCE_KEY_FORMATS[ScheduleCadence.DAILY],
    PeriodGranularity.WEEK: _CADENCE_KEY_FORMATS[ScheduleCadence.WEEKLY],
    PeriodGranularity.MONTH: _CADENCE_KEY_FORMATS[ScheduleCadence.MONTHLY],
}
_TIMESTAMP_KEY_FORMAT = (
    "the local time of one of its ticks, with its offset (e.g. 2026-12-13T02:00+01:00)"
)


class ExecutionPeriodSource(NldStrEnum):
    """Where the period an execution serves comes from.

    ``SCHEDULE`` is the latest tick of a schedule-triggered task's cron,
    ``PREDECESSORS`` the periods its predecessors recorded, ``CALENDAR`` the
    latest tick of the calendar a flow-triggered task inherits, ``FREQUENCY``
    the declared frequency of a task whose calendar is unknown, and
    ``FORCED`` the ``--period`` of ``nld flow execute``.

    Example:
        >>> str(ExecutionPeriodSource.FORCED)
        'forced'
    """

    SCHEDULE = "schedule"
    PREDECESSORS = "predecessors"
    CALENDAR = "calendar"
    FREQUENCY = "frequency"
    FORCED = "forced"


class ExecutionPeriod(NldBaseModel):
    """The period an execution serves (ADR 0007).

    ``period_key`` names the period in the task's calendar, or in the period
    calendar of its declared frequency. ``scheduled_at`` is the tick serving
    it, None when no tick is known: a period that comes from a frequency has
    none.

    Example:
        >>> ExecutionPeriod(
        ...     period_key="2026-12-13",
        ...     scheduled_at=datetime.datetime.fromisoformat("2026-12-13T02:00+01:00"),
        ...     source=ExecutionPeriodSource.SCHEDULE,
        ... ).describe()
        '2026-12-13, scheduled at 2026-12-13T02:00:00+01:00 (schedule)'
    """

    period_key: str
    scheduled_at: datetime.datetime | None = None
    source: ExecutionPeriodSource

    def describe(self) -> str:
        """Describe the period in one log line.

        Example:
            >>> ExecutionPeriod(
            ...     period_key="2026-W50",
            ...     source=ExecutionPeriodSource.FREQUENCY,
            ... ).describe()
            '2026-W50 (frequency)'
        """
        if self.scheduled_at is None:
            return f"{self.period_key} ({self.source})"
        return (
            f"{self.period_key}, scheduled at {self.scheduled_at.isoformat()} "
            f"({self.source})"
        )


class RecordedPredecessorRun(NldBaseModel):
    """A run a predecessor recorded in the execution history.

    ``state`` is the scheduling state of its outcome (``SUCCESS``,
    ``WARNING`` or ``FAILED``), compared with the states of the edge.

    Example:
        >>> RecordedPredecessorRun(
        ...     period_key="2026-12-13",
        ...     started_at=datetime.datetime(2026, 12, 13, 2, tzinfo=datetime.UTC),
        ...     state="SUCCESS",
        ... ).period_key
        '2026-12-13'
    """

    period_key: str
    started_at: datetime.datetime
    state: SchedulingExecutionState


def split_period_range(argument: str) -> tuple[str, str] | None:
    """Split a ``--period`` argument into the two ends of a range.

    Returns None for a single period, and the ``(from, to)`` keys of an
    inclusive range written ``<from>..<to>``.

    Raises:
        NldExecutionPeriodError: If the range misses an end or has more
            than two of them.

    Example:
        >>> split_period_range("2026-12-01..2026-12-03")
        ('2026-12-01', '2026-12-03')
        >>> split_period_range("2026-12-01") is None
        True
    """
    if PERIOD_RANGE_SEPARATOR not in argument:
        return None
    parts = argument.split(PERIOD_RANGE_SEPARATOR)
    if len(parts) != 2 or not all(part.strip() for part in parts):
        raise NldExecutionPeriodError(
            f"Invalid period range '{argument}': expected <from>..<to>, both "
            "ends included (e.g. 2026-12-01..2026-12-03)"
        )
    return parts[0].strip(), parts[1].strip()


class _PeriodReference(NldBaseModel):
    """The calendar a task's periods are keyed in.

    It is the task's own calendar, or when it has none the period calendar
    of its declared daily, weekly or monthly frequency, whose periods have
    no tick.
    """

    calendar: ScheduleCalendar | None = None
    period_calendar: PeriodCalendar | None = None

    def canonical_key(self, key: str) -> str:
        """Return the canonical key of a period, raising when it does not fit.

        Raises:
            ValueError: If the key is malformed for the reference, or names
                a period the calendar does not serve.
        """
        if self.calendar is not None:
            return self.calendar.period_key(self.calendar.tick_of(key))
        return self._require_period_calendar().normalize_key(key)

    def sort_instant(self, key: str) -> datetime.datetime:
        """Return the instant periods are ordered by: the tick, or the start."""
        if self.calendar is not None:
            return self.calendar.tick_of(key)
        period_calendar = self._require_period_calendar()
        return datetime.datetime.combine(
            period_calendar.parse_key(key),
            time=datetime.time.min,
            tzinfo=zoneinfo.ZoneInfo(period_calendar.timezone),
        )

    def next_key(self, key: str) -> str:
        """Return the key of the period after a key, closed periods skipped."""
        if self.calendar is not None:
            return self.calendar.next_period_key(key)
        period_calendar = self._require_period_calendar()
        return period_calendar.format_key(
            period_calendar.get_next_period_start(period_calendar.parse_key(key)),
        )

    def key_of(self, moment: datetime.datetime) -> str:
        """Return the key of the period of the calendar day of an instant."""
        if self.calendar is not None:
            return self.calendar.period_key(moment)
        period_calendar = self._require_period_calendar()
        return period_calendar.format_key(period_calendar.get_reference_day(moment))

    def scheduled_at(self, key: str) -> datetime.datetime | None:
        """Return the tick serving a period, None without a calendar."""
        if self.calendar is None:
            return None
        return self.calendar.tick_of(key)

    def enumerate(self, from_key: str, to_key: str) -> list[str]:
        """Return the periods from one key to another, both included.

        A calendar skips the periods it does not serve.

        Raises:
            ValueError: If the range is reversed.
        """
        if self.calendar is None:
            return self._require_period_calendar().enumerate_keys(
                from_key,
                to_key=to_key,
            )
        end_tick = self.calendar.tick_of(to_key)
        if self.calendar.tick_of(from_key) > end_tick:
            raise ValueError(
                f"Period range is reversed: '{from_key}' is after '{to_key}'"
            )
        keys = [from_key]
        while keys[-1] != to_key:
            next_key = self.calendar.next_period_key(keys[-1])
            if self.calendar.tick_of(next_key) > end_tick:
                break
            keys.append(next_key)
        return keys

    def describe_format(self) -> str:
        """Describe the keys the reference accepts, for an error message."""
        if self.calendar is not None:
            key_format = _CADENCE_KEY_FORMATS.get(
                self.calendar.cadence,
                _TIMESTAMP_KEY_FORMAT,
            )
            return f"{key_format}, served by its calendar '{self.calendar.describe()}'"
        period_calendar = self._require_period_calendar()
        return _GRANULARITY_KEY_FORMATS[PeriodGranularity(period_calendar.granularity)]

    def _require_period_calendar(self) -> PeriodCalendar:
        """Return the period calendar of a reference that has no calendar."""
        if self.period_calendar is None:
            raise ValueError("A period reference needs a calendar or a frequency")
        return self.period_calendar


class ExecutionPeriodResolver:
    """Determine the period an execution of a scheduled task serves (ADR 0007).

    The period comes from the environment's resolved ``SchedulingGraph``:

    - a schedule-triggered task serves the period of the latest tick of its
      cron at or before the start;
    - a flow-triggered task serves the period its predecessors recorded,
      combined by its rule: ``all`` the latest period every constrained
      predecessor has, ``any`` the period of the most recent qualifying run,
      ``at_least`` the latest period that many of them have. A
      ``previous_period`` predecessor's period is shifted one period forward.
      ``since_last_run``, external and unreadable predecessors constrain no
      period. Without a recorded period, the task serves the latest tick of
      the calendar it inherits;
    - a task whose calendar is unknown falls back on its declared ``daily``,
      ``weekly`` or ``monthly`` frequency, in ``timezone``: the local date,
      ISO week or month of the start, with no tick.

    The recorded runs are read by the caller, since reading them needs the
    execution backends: ``predecessor_runs`` maps the id of every readable
    constrained predecessor to its runs.

    Example:
        >>> graph = SchedulingGraph()
        >>> graph.add_task(
        ...     node_id="sales.load_orders",
        ...     namespace="sales",
        ...     task_name="load_orders",
        ...     trigger_kind="schedule",
        ...     cron="0 2 * * *",
        ... )
        'sales.load_orders'
        >>> graph.set_schedule(
        ...     "sales.load_orders",
        ...     calendar=ScheduleCalendar(cron="0 2 * * *", timezone="Europe/Paris"),
        ...     derived_cadence=ScheduleCadence.DAILY,
        ... )
        >>> ExecutionPeriodResolver(graph=graph).determine(
        ...     "sales.load_orders",
        ...     started_at=datetime.datetime.fromisoformat("2026-12-14T00:30+01:00"),
        ...     predecessor_runs={},
        ... ).describe()
        '2026-12-13, scheduled at 2026-12-13T02:00:00+01:00 (schedule)'
    """

    def __init__(
        self,
        graph: SchedulingGraph,
        timezone: str | None = None,
    ) -> None:
        self._graph = graph
        self._timezone = (
            timezone if timezone is not None else DEFAULT_SCHEDULING_TIMEZONE
        )

    def constrained_predecessor_ids(self, node_id: str) -> list[str]:
        """Return the local predecessors whose recorded periods constrain a task.

        They are the predecessors of a flow-triggered task that are not
        external and whose alignment is ``same_period`` or
        ``previous_period``.

        Raises:
            KeyError: If the node is not in the graph.
        """
        if self._graph.get_trigger_kind(node_id) != "flow":
            return []
        return [
            upstream_id
            for upstream_id in self._graph.upstream_node_ids(node_id)
            if self._graph.get_trigger_kind(upstream_id) != EXTERNAL_TRIGGER_KIND
            and self._graph.get_predecessor_alignment(
                node_id,
                predecessor_id=upstream_id,
            )
            in _CONSTRAINING_ALIGNMENTS
        ]

    def determine(
        self,
        node_id: str,
        started_at: datetime.datetime,
        predecessor_runs: dict[str, list[RecordedPredecessorRun]],
    ) -> ExecutionPeriod | None:
        """Return the period an execution started at ``started_at`` serves.

        Returns None when no period applies: a task on demand, a schedule
        whose cron is not portable, or a task with neither a calendar nor a
        daily, weekly or monthly frequency.

        Raises:
            KeyError: If the node is not in the graph.
            ValueError: If ``started_at`` is naive.
        """
        if started_at.tzinfo is None or started_at.utcoffset() is None:
            raise ValueError(
                f"'started_at' must be timezone-aware, received {started_at}"
            )
        trigger_kind = self._graph.get_trigger_kind(node_id)
        if trigger_kind == "schedule":
            calendar = self._graph.get_calendar(node_id)
            if calendar is None:
                return None
            return self._latest_tick_period(
                calendar=calendar,
                started_at=started_at,
                source=ExecutionPeriodSource.SCHEDULE,
            )
        if trigger_kind != "flow":
            return None
        if self._graph.get_derived_cadence(node_id) == ScheduleCadence.ON_DEMAND:
            return None
        reference = self._get_reference(node_id)
        if reference is None:
            return None
        recorded_key = self._combine_recorded_periods(
            node_id=node_id,
            reference=reference,
            predecessor_runs=predecessor_runs,
        )
        if recorded_key is not None:
            return ExecutionPeriod(
                period_key=recorded_key,
                scheduled_at=reference.scheduled_at(recorded_key),
                source=ExecutionPeriodSource.PREDECESSORS,
            )
        if reference.calendar is not None:
            return self._latest_tick_period(
                calendar=reference.calendar,
                started_at=started_at,
                source=ExecutionPeriodSource.CALENDAR,
            )
        return ExecutionPeriod(
            period_key=reference.key_of(started_at),
            source=ExecutionPeriodSource.FREQUENCY,
        )

    def resolve_forced(self, node_id: str, period_key: str) -> ExecutionPeriod:
        """Return the period a ``--period`` key names for a task.

        The key is read in the task's calendar, or when it has none in the
        period calendar of its declared ``daily``, ``weekly`` or ``monthly``
        frequency, whatever its derived cadence: a forced run is a manual
        run. The period has no tick without a calendar.

        Raises:
            NldExecutionPeriodError: If the task has neither, or the key does
                not fit them.

        Example:
            >>> graph = SchedulingGraph()
            >>> graph.add_task(
            ...     node_id="sales.report",
            ...     namespace="sales",
            ...     task_name="report",
            ...     trigger_kind="flow",
            ...     frequency=ExecutionFrequency.WEEKLY,
            ... )
            'sales.report'
            >>> ExecutionPeriodResolver(graph=graph).resolve_forced(
            ...     "sales.report",
            ...     period_key="2026-W50",
            ... ).describe()
            '2026-W50 (forced)'
        """
        reference = self._require_forced_reference(node_id)
        try:
            key = reference.canonical_key(period_key)
        except ValueError as error:
            raise NldExecutionPeriodError(
                f"Period '{period_key}' does not fit task '{node_id}': {error}. "
                f"Expected {reference.describe_format()}."
            ) from error
        return ExecutionPeriod(
            period_key=key,
            scheduled_at=reference.scheduled_at(key),
            source=ExecutionPeriodSource.FORCED,
        )

    def expand_range(
        self,
        node_id: str,
        from_key: str,
        to_key: str,
    ) -> list[ExecutionPeriod]:
        """Return every period of a ``--period <from>..<to>`` range, in order.

        Both ends are included, and a calendar skips the periods it does not
        serve.

        Raises:
            NldExecutionPeriodError: If an end does not fit the task, or the
                range is reversed.

        Example:
            >>> graph = SchedulingGraph()
            >>> graph.add_task(
            ...     node_id="sales.report",
            ...     namespace="sales",
            ...     task_name="report",
            ...     trigger_kind="flow",
            ...     frequency=ExecutionFrequency.DAILY,
            ... )
            'sales.report'
            >>> [
            ...     period.period_key
            ...     for period in ExecutionPeriodResolver(graph=graph).expand_range(
            ...         "sales.report",
            ...         from_key="2026-12-01",
            ...         to_key="2026-12-03",
            ...     )
            ... ]
            ['2026-12-01', '2026-12-02', '2026-12-03']
        """
        start = self.resolve_forced(
            node_id,
            period_key=from_key,
        )
        end = self.resolve_forced(
            node_id,
            period_key=to_key,
        )
        reference = self._require_forced_reference(node_id)
        try:
            keys = reference.enumerate(
                start.period_key,
                to_key=end.period_key,
            )
        except ValueError as error:
            raise NldExecutionPeriodError(
                f"Invalid period range for task '{node_id}': {error}"
            ) from error
        return [
            ExecutionPeriod(
                period_key=key,
                scheduled_at=reference.scheduled_at(key),
                source=ExecutionPeriodSource.FORCED,
            )
            for key in keys
        ]

    def _get_reference(self, node_id: str) -> _PeriodReference | None:
        """Return the calendar, else the declared frequency's, else None."""
        calendar = self._graph.get_calendar(node_id)
        if calendar is not None:
            return _PeriodReference(calendar=calendar)
        frequency = self._graph.get_frequency(node_id)
        granularity = (
            _FREQUENCY_GRANULARITIES.get(frequency) if frequency is not None else None
        )
        if granularity is None:
            return None
        return _PeriodReference(
            period_calendar=PeriodCalendar(
                granularity=granularity,
                timezone=self._timezone,
            ),
        )

    def _require_forced_reference(self, node_id: str) -> _PeriodReference:
        """Return the reference of a forced period, refusing a task without one."""
        reference = self._get_reference(node_id)
        if reference is None:
            frequency = self._graph.get_frequency(node_id)
            declared = f"'{frequency}'" if frequency is not None else "not declared"
            raise NldExecutionPeriodError(
                f"Task '{node_id}' takes no --period: it has no calendar (derived "
                f"cadence '{self._graph.get_derived_cadence(node_id)}') and its "
                f"declared frequency is {declared}, while a period needs a "
                "calendar or a daily, weekly or monthly frequency"
            )
        return reference

    def _combine_recorded_periods(
        self,
        node_id: str,
        reference: _PeriodReference,
        predecessor_runs: dict[str, list[RecordedPredecessorRun]],
    ) -> str | None:
        """Return the period the readable predecessors' runs give, if any."""
        readable_ids = [
            predecessor_id
            for predecessor_id in self.constrained_predecessor_ids(node_id)
            if predecessor_id in predecessor_runs
        ]
        if not readable_ids:
            return None
        latest_runs_by_id = {
            predecessor_id: self._qualifying_periods(
                node_id=node_id,
                predecessor_id=predecessor_id,
                reference=reference,
                runs=predecessor_runs[predecessor_id],
            )
            for predecessor_id in readable_ids
        }
        rule = self._graph.get_rule(node_id) or DependencyRule.ALL
        if rule == DependencyRule.ANY:
            return self._most_recent_period(
                latest_runs_by_id=latest_runs_by_id,
                reference=reference,
            )
        if rule == DependencyRule.ALL:
            common_keys = set.intersection(
                *(set(latest_runs) for latest_runs in latest_runs_by_id.values()),
            )
            return self._latest_key(
                keys=common_keys,
                reference=reference,
            )
        unconstrained_count = len(self._graph.upstream_node_ids(node_id)) - len(
            readable_ids,
        )
        required_count = rule.required_count(
            len(self._graph.upstream_node_ids(node_id)),
            min_satisfied=self._graph.get_min_satisfied(node_id),
        )
        supported_keys = {
            key
            for latest_runs in latest_runs_by_id.values()
            for key in latest_runs
            if unconstrained_count
            + sum(key in other_runs for other_runs in latest_runs_by_id.values())
            >= required_count
        }
        return self._latest_key(
            keys=supported_keys,
            reference=reference,
        )

    def _qualifying_periods(
        self,
        node_id: str,
        predecessor_id: str,
        reference: _PeriodReference,
        runs: list[RecordedPredecessorRun],
    ) -> dict[str, datetime.datetime]:
        """Return the periods a predecessor's qualifying runs serve the task.

        Each period maps to its latest run. A run ending in a state the edge
        does not accept, or keyed outside the task's reference, is skipped,
        and a ``previous_period`` predecessor's period is shifted forward.
        """
        states = self._graph.get_predecessor_states(
            node_id,
            predecessor_id=predecessor_id,
        )
        is_previous_period = (
            self._graph.get_predecessor_alignment(
                node_id,
                predecessor_id=predecessor_id,
            )
            == DependencyAlignment.PREVIOUS_PERIOD
        )
        latest_runs: dict[str, datetime.datetime] = {}
        for run in runs:
            if run.state not in states:
                continue
            try:
                key = reference.canonical_key(run.period_key)
                if is_previous_period:
                    key = reference.next_key(key)
            except ValueError:
                continue
            known = latest_runs.get(key)
            if known is None or run.started_at > known:
                latest_runs[key] = run.started_at
        return latest_runs

    @staticmethod
    def _most_recent_period(
        latest_runs_by_id: dict[str, dict[str, datetime.datetime]],
        reference: _PeriodReference,
    ) -> str | None:
        """Return the period of the most recent qualifying run, the latest on ties."""
        candidates = [
            (started_at, reference.sort_instant(key), key)
            for latest_runs in latest_runs_by_id.values()
            for key, started_at in latest_runs.items()
        ]
        if not candidates:
            return None
        return max(candidates)[2]

    @staticmethod
    def _latest_key(
        keys: set[str],
        reference: _PeriodReference,
    ) -> str | None:
        """Return the latest of a set of period keys, None when it is empty."""
        if not keys:
            return None
        return max(keys, key=reference.sort_instant)

    @staticmethod
    def _latest_tick_period(
        calendar: ScheduleCalendar,
        started_at: datetime.datetime,
        source: ExecutionPeriodSource,
    ) -> ExecutionPeriod:
        """Return the period of the latest tick at or before an instant."""
        tick = calendar.previous_tick(started_at + _ONE_MICROSECOND)
        return ExecutionPeriod(
            period_key=calendar.period_key(tick),
            scheduled_at=tick,
            source=source,
        )
