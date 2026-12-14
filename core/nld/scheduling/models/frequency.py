from nld.utils import NldStrEnum


class ExecutionFrequency(NldStrEnum):
    """Cadence at which a scheduled asset is intended to be executed.

    This is declared metadata, the cadence the asset is meant to deliver to
    its consumers: a cron only says when a run fires. It stays declared, and
    is never overwritten by the trigger. nld derives separately the cadence
    the asset actually runs at, a ``ScheduleCadence`` (from the cron, or from
    the predecessors of a flow-triggered asset), and
    ``nld scheduling validate`` warns when the derived cadence is less
    frequent than the declared one.

    ``INTRADAY`` means several runs a day but coarser than hourly (every few
    hours). ``ON_DEMAND`` means no intended cadence: the asset runs when it is
    asked to, so it is excluded from cadence comparisons.
    """

    CONTINUOUS = "continuous"
    HOURLY = "hourly"
    INTRADAY = "intraday"
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    YEARLY = "yearly"
    ON_DEMAND = "on_demand"

    @property
    def cadence_rank(self) -> int | None:
        """Rank ascending from the most frequent cadence, None when cadence-less."""
        return _CADENCE_RANKS.get(self)

    @property
    def expected_interval_seconds(self) -> int | None:
        """Longest gap two consecutive deliveries should show, None when cadence-less.

        This is the yardstick any "is this asset late?" comparison uses, so it
        lives here rather than in each report: a continuous asset is expected
        to deliver within the hour, a monthly one within 31 days.
        """
        return _EXPECTED_INTERVAL_SECONDS.get(self)

    def is_more_frequent_than(self, other: "ExecutionFrequency") -> bool:
        """Whether this cadence delivers more often than another one.

        A cadence-less frequency (``ON_DEMAND``) never compares, so the answer
        is False as soon as either side has no rank.
        """
        own_rank = self.cadence_rank
        other_rank = other.cadence_rank
        if own_rank is None or other_rank is None:
            return False
        return own_rank < other_rank


_CADENCE_RANKS: dict[ExecutionFrequency, int] = {
    ExecutionFrequency.CONTINUOUS: 0,
    ExecutionFrequency.HOURLY: 1,
    ExecutionFrequency.INTRADAY: 2,
    ExecutionFrequency.DAILY: 3,
    ExecutionFrequency.WEEKLY: 4,
    ExecutionFrequency.MONTHLY: 5,
    ExecutionFrequency.QUARTERLY: 6,
    ExecutionFrequency.YEARLY: 7,
}


_EXPECTED_INTERVAL_SECONDS: dict[ExecutionFrequency, int] = {
    ExecutionFrequency.CONTINUOUS: 3600,
    ExecutionFrequency.HOURLY: 3600,
    ExecutionFrequency.INTRADAY: 6 * 3600,
    ExecutionFrequency.DAILY: 24 * 3600,
    ExecutionFrequency.WEEKLY: 7 * 24 * 3600,
    ExecutionFrequency.MONTHLY: 31 * 24 * 3600,
    ExecutionFrequency.QUARTERLY: 92 * 24 * 3600,
    ExecutionFrequency.YEARLY: 366 * 24 * 3600,
}


def coarsest_frequency(
    frequencies: list[ExecutionFrequency],
) -> ExecutionFrequency | None:
    """Return the least frequent cadence of a set, ignoring cadence-less ones."""
    ranked = [
        frequency for frequency in frequencies if frequency.cadence_rank is not None
    ]
    if not ranked:
        return None
    return max(ranked, key=lambda frequency: frequency.cadence_rank or 0)
