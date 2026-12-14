from nld.utils import NldStrEnum


class DependencyRule(NldStrEnum):
    """Which predecessors of a flow-triggered task it waits for.

    ``ALL`` waits for every predecessor, today's only behaviour and the
    default. ``ANY`` runs after the first of them, ``AT_LEAST`` after
    ``min_satisfied`` of them. The rule applies to the effective predecessor
    list: the declared ``predecessors``, or the derived lineage adjusted by
    ``additional_predecessors`` and ``excluded_predecessors``.

    Example:
        >>> DependencyRule.ANY.required_count(3, min_satisfied=None)
        1
        >>> DependencyRule.AT_LEAST.required_count(3, min_satisfied=2)
        2
    """

    ALL = "all"
    ANY = "any"
    AT_LEAST = "at_least"

    def required_count(self, predecessor_count: int, min_satisfied: int | None) -> int:
        """Return how many predecessors the rule waits for.

        Args:
            predecessor_count: The number of effective predecessors.
            min_satisfied: The count an ``AT_LEAST`` rule asks for.

        Returns:
            ``predecessor_count`` for ``ALL``, 1 for ``ANY`` and
            ``min_satisfied`` for ``AT_LEAST``.

        Raises:
            ValueError: If the rule is ``AT_LEAST`` and ``min_satisfied`` is None.

        Example:
            >>> DependencyRule.ALL.required_count(4, min_satisfied=None)
            4
        """
        if self == DependencyRule.ALL:
            return predecessor_count
        if self == DependencyRule.ANY:
            return 1
        if min_satisfied is None:
            raise ValueError("rule 'at_least' needs min_satisfied")
        return min_satisfied


class DependencyAlignment(NldStrEnum):
    """Which run of a predecessor a flow-triggered task depends on.

    ``SAME_PERIOD`` is the predecessor's run for the same period key, the
    default. ``PREVIOUS_PERIOD`` is its run for the previous period, and
    ``SINCE_LAST_RUN`` any of its runs completed since the task last ran,
    whatever the period: the only meaningful choice for a predecessor that
    runs on demand. The wording and the scheduler support iterate the
    values in this order.

    Example:
        >>> [str(alignment) for alignment in DependencyAlignment]
        ['same_period', 'previous_period', 'since_last_run']
    """

    SAME_PERIOD = "same_period"
    PREVIOUS_PERIOD = "previous_period"
    SINCE_LAST_RUN = "since_last_run"
