import datetime
import functools
import itertools

from cronsim import CronSim

from nld.scheduling.models import DependencyRule, ExecutionFrequency
from nld.utils import NldStrEnum

_SAMPLE_START = datetime.datetime(
    year=2001,
    month=1,
    day=1,
)
_SAMPLE_END = datetime.datetime(
    year=2003,
    month=1,
    day=1,
)
_HOURS_PER_DAY = 24
_DAYS_PER_WEEK = 7
_MONTHS_PER_YEAR = 12


class ScheduleCadence(NldStrEnum):
    """Cadence nld derives from a task's trigger.

    ``HOURLY`` to ``MONTHLY`` and ``IRREGULAR`` classify a cron. ``ON_DEMAND``
    is a task that will not run on its own: it is disabled, has no trigger,
    or waits on a predecessor that is not scheduled. ``UNKNOWN`` is a task
    whose cadence cannot be derived: an invalid cron, a cycle, an external
    predecessor outside the loaded projects, or an ``at_least`` rule asking
    for more predecessors than the task has.

    Example:
        >>> ScheduleCadence.DAILY.frequency
        <ExecutionFrequency.DAILY: 'daily'>
        >>> ScheduleCadence.IRREGULAR.frequency is None
        True
    """

    HOURLY = "hourly"
    INTRADAY = "intraday"
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    IRREGULAR = "irregular"
    ON_DEMAND = "on_demand"
    UNKNOWN = "unknown"

    @property
    def frequency(self) -> ExecutionFrequency | None:
        """Return the ExecutionFrequency of the same name, None when it has none."""
        return _CADENCE_FREQUENCIES.get(self)


_CADENCE_FREQUENCIES: dict[ScheduleCadence, ExecutionFrequency] = {
    ScheduleCadence.HOURLY: ExecutionFrequency.HOURLY,
    ScheduleCadence.INTRADAY: ExecutionFrequency.INTRADAY,
    ScheduleCadence.DAILY: ExecutionFrequency.DAILY,
    ScheduleCadence.WEEKLY: ExecutionFrequency.WEEKLY,
    ScheduleCadence.MONTHLY: ExecutionFrequency.MONTHLY,
    ScheduleCadence.ON_DEMAND: ExecutionFrequency.ON_DEMAND,
}

# Most to least frequent: a predecessor that never runs is the least frequent.
_CADENCE_ORDER: list[ScheduleCadence] = [
    ScheduleCadence.HOURLY,
    ScheduleCadence.INTRADAY,
    ScheduleCadence.DAILY,
    ScheduleCadence.WEEKLY,
    ScheduleCadence.MONTHLY,
    ScheduleCadence.IRREGULAR,
    ScheduleCadence.ON_DEMAND,
]


@functools.lru_cache(maxsize=256)
def classify_cadence(expression: str) -> ScheduleCadence:
    """Classify a 5-field cron expression from the gaps between its ticks.

    The classification reads wall times, so it does not depend on the
    timezone. A cron firing in every hour is hourly, any other cron firing
    more than once a day is intraday. Otherwise two years of ticks decide:
    a smallest gap of one day is daily, closed days allowed (``0 6 * * 1-5``),
    gaps of exactly seven days are weekly, one tick in each calendar month is
    monthly, and anything else (quarterly, yearly, twice a week) is irregular.

    Args:
        expression: A 5-field expression, as ``parse_portable_cron`` returns.

    Returns:
        The cadence of the cron, never ``ON_DEMAND`` nor ``UNKNOWN``.

    Example:
        >>> classify_cadence("0 6 * * 1-5")
        <ScheduleCadence.DAILY: 'daily'>
        >>> classify_cadence("0 */6 * * *")
        <ScheduleCadence.INTRADAY: 'intraday'>
    """
    probe = CronSim(
        expression,
        dt=_SAMPLE_START,
    )
    if len(probe.hours) == _HOURS_PER_DAY:
        return ScheduleCadence.HOURLY
    if len(probe.hours) * len(probe.minutes) > 1:
        return ScheduleCadence.INTRADAY

    # cronsim yields strictly after its start, so it starts one minute early.
    ticks = list(
        itertools.takewhile(
            lambda wall: wall < _SAMPLE_END,
            CronSim(
                expression,
                dt=_SAMPLE_START - datetime.timedelta(minutes=1),
            ),
        )
    )
    if len(ticks) < 2:
        return ScheduleCadence.IRREGULAR
    day_gaps = [
        (later.date() - earlier.date()).days
        for earlier, later in itertools.pairwise(ticks)
    ]
    if min(day_gaps) == 1:
        return ScheduleCadence.DAILY
    if all(gap == _DAYS_PER_WEEK for gap in day_gaps):
        return ScheduleCadence.WEEKLY
    month_indexes = [wall.year * _MONTHS_PER_YEAR + wall.month for wall in ticks]
    if all(
        later - earlier == 1 for earlier, later in itertools.pairwise(month_indexes)
    ):
        return ScheduleCadence.MONTHLY
    return ScheduleCadence.IRREGULAR


def combine_cadences(
    cadences: list[ScheduleCadence],
    rule: DependencyRule,
    min_satisfied: int | None = None,
) -> ScheduleCadence:
    """Combine the cadences of a task's predecessors under its dependency rule.

    The cadences are sorted from the most to the least frequent: hourly,
    intraday, daily, weekly, monthly, irregular, then on demand, since a
    predecessor that never runs is the least frequent. The rule picks a
    position n in that list: the last for ``all``, the first for ``any`` and
    the ``min_satisfied``-th for ``at_least``. The first rule that applies
    wins:

    1. no predecessor: the task is on demand;
    2. n outside ``1..count``: unknown;
    3. no unknown cadence: the n-th of the sorted list;
    4. some unknown: on demand when at least ``count - n + 1`` cadences are
       on demand, since the n-th is then on demand wherever the unknown ones
       fall, otherwise unknown.

    For ``all`` this is ``combine_all_cadences``.

    Args:
        cadences: The cadences of the predecessors, one per predecessor.
        rule: Which predecessors the task waits for.
        min_satisfied: The count an ``at_least`` rule asks for.

    Returns:
        The cadence of the task.

    Example:
        >>> combine_cadences(
        ...     [ScheduleCadence.DAILY, ScheduleCadence.WEEKLY],
        ...     rule=DependencyRule.ANY,
        ... )
        <ScheduleCadence.DAILY: 'daily'>
        >>> combine_cadences(
        ...     [ScheduleCadence.HOURLY, ScheduleCadence.DAILY, ScheduleCadence.WEEKLY],
        ...     rule=DependencyRule.AT_LEAST,
        ...     min_satisfied=2,
        ... )
        <ScheduleCadence.DAILY: 'daily'>
    """
    if not cadences:
        return ScheduleCadence.ON_DEMAND
    count = len(cadences)
    position = rule.required_count(
        predecessor_count=count,
        min_satisfied=min_satisfied,
    )
    if not 1 <= position <= count:
        return ScheduleCadence.UNKNOWN
    if ScheduleCadence.UNKNOWN not in cadences:
        ordered = sorted(
            cadences,
            key=_CADENCE_ORDER.index,
        )
        return ordered[position - 1]
    if cadences.count(ScheduleCadence.ON_DEMAND) >= count - position + 1:
        return ScheduleCadence.ON_DEMAND
    return ScheduleCadence.UNKNOWN


def combine_all_cadences(cadences: list[ScheduleCadence]) -> ScheduleCadence:
    """Combine the cadences of predecessors that must all have run.

    A task that waits on all its predecessors runs as often as the least
    frequent of them. A task without predecessors, or with one that will not
    run, is on demand; an unknown or irregular predecessor makes the task
    unknown or irregular in turn.

    Args:
        cadences: The cadences of the predecessors, one per predecessor.

    Returns:
        The cadence of the task waiting on all of them.

    Example:
        >>> combine_all_cadences([ScheduleCadence.HOURLY, ScheduleCadence.WEEKLY])
        <ScheduleCadence.WEEKLY: 'weekly'>
        >>> combine_all_cadences([ScheduleCadence.DAILY, ScheduleCadence.ON_DEMAND])
        <ScheduleCadence.ON_DEMAND: 'on_demand'>
    """
    return combine_cadences(
        cadences,
        rule=DependencyRule.ALL,
    )


def is_cadence_below_declared(
    derived: ScheduleCadence,
    declared: ExecutionFrequency | None,
) -> bool:
    """Whether a derived cadence runs less often than the declared frequency.

    A task that will not run on its own (``ON_DEMAND``) is below any declared
    cadence. An irregular or unknown cadence never compares, nor does a
    declared frequency without a cadence (``on_demand``) or no declaration.

    Args:
        derived: The cadence nld derives from the trigger.
        declared: The frequency the task declares, if any.

    Returns:
        True when the task is promised more often than it will run.

    Example:
        >>> is_cadence_below_declared(
        ...     ScheduleCadence.DAILY,
        ...     declared=ExecutionFrequency.INTRADAY,
        ... )
        True
    """
    if declared is None or declared.cadence_rank is None:
        return False
    if derived == ScheduleCadence.ON_DEMAND:
        return True
    derived_frequency = derived.frequency
    if derived_frequency is None:
        return False
    return declared.is_more_frequent_than(derived_frequency)
