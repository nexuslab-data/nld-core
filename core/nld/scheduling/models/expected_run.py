import datetime

from pydantic import Field

from nld.pydantic import NldBaseModel
from nld.scheduling.models.dependency import DependencyAlignment, DependencyRule


class ExpectedRunDependency(NldBaseModel):
    """A predecessor run an expected run depends on.

    ``task`` is the predecessor's node id and ``alignment`` which of its runs
    counts. ``period_key`` names that run's period, in the calendar of the
    depending task: the same key for ``same_period``, the previous one for
    ``previous_period``, and None for ``since_last_run``, which is the
    predecessor's latest run whatever its period. ``external`` marks a
    predecessor that lives in another data product.

    Example:
        >>> ExpectedRunDependency(
        ...     alignment=DependencyAlignment.PREVIOUS_PERIOD,
        ...     period_key="2026-03-27",
        ...     task="sales.load_rates",
        ... ).external
        False
    """

    alignment: DependencyAlignment
    external: bool = False
    period_key: str | None = None
    task: str


class ExpectedRun(NldBaseModel):
    """A run nld expects of a task: the task, the period it serves, its tick.

    A schedule-triggered task has one expected run per tick of its cron, and
    no ``rule``. A flow-triggered task has one per period of the calendar it
    inherits from its predecessors, and ``tick`` is the tick of that
    calendar for the period. ``dependencies`` lists the predecessor runs it
    waits on, and ``rule`` with ``min_satisfied`` how many of them it needs.
    The expected start, the duration and the deadline are step 2 of #760:
    an expected run carries none of them.

    Example:
        >>> ExpectedRun(
        ...     period_key="2026-03-28",
        ...     task="sales.load_customer",
        ...     tick=datetime.datetime.fromisoformat("2026-03-28T02:00+01:00"),
        ... ).dependencies
        []
    """

    dependencies: list[ExpectedRunDependency] = Field(default_factory=list)
    min_satisfied: int | None = None
    period_key: str
    rule: DependencyRule | None = None
    task: str
    tick: datetime.datetime
