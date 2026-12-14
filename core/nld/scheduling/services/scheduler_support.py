from pydantic import Field

from nld.pydantic import NldBaseModel
from nld.scheduling.calendar import ScheduleCadence
from nld.scheduling.models import DependencyAlignment, DependencyRule
from nld.scheduling.services.graph import SchedulingGraph

RULE_SETTING = "rule"
ALIGNMENT_SETTING = "alignment"

_UNCHECKED_CADENCES = (ScheduleCadence.UNKNOWN, ScheduleCadence.ON_DEMAND)


class AlignmentSupport(NldBaseModel):
    """An alignment a scheduler can express, and on which calendars.

    ``calendar_cadences`` lists the cadences of the task calendars the
    alignment is expressed on, None meaning any calendar: Kestra 2.1 lines
    up ``same_period`` predecessors with a one-day window, so only on daily
    calendars.

    Example:
        >>> AlignmentSupport(
        ...     alignment=DependencyAlignment.SAME_PERIOD,
        ...     calendar_cadences=[ScheduleCadence.DAILY],
        ... ).calendar_cadences
        [<ScheduleCadence.DAILY: 'daily'>]
    """

    alignment: DependencyAlignment
    calendar_cadences: list[ScheduleCadence] | None = None


class SchedulerSupport(NldBaseModel):
    """The dependency settings a scheduler can express.

    A scheduler generator declares it, and reports by flow, before
    generating, every setting ``find_unsupported_settings`` returns, instead
    of approximating it in silence. nld-core ships no declaration: each
    generator owns its own.

    Example:
        The declaration of Kestra 2.1, whose Flow trigger has the modes
        ``ALL``, ``ANY`` and ``AT_LEAST``, and a window that lines up runs
        by day:

        >>> kestra = SchedulerSupport(
        ...     name="kestra-2.1",
        ...     rules=[DependencyRule.ALL, DependencyRule.ANY, DependencyRule.AT_LEAST],
        ...     alignments=[
        ...         AlignmentSupport(
        ...             alignment=DependencyAlignment.SAME_PERIOD,
        ...             calendar_cadences=[ScheduleCadence.DAILY],
        ...         ),
        ...     ],
        ... )
        >>> kestra.get_alignment_support(DependencyAlignment.PREVIOUS_PERIOD) is None
        True
    """

    alignments: list[AlignmentSupport]
    name: str
    rules: list[DependencyRule]

    def get_alignment_support(
        self,
        alignment: DependencyAlignment,
    ) -> AlignmentSupport | None:
        """Return how the scheduler supports an alignment, None when it cannot."""
        for alignment_support in self.alignments:
            if alignment_support.alignment == alignment:
                return alignment_support
        return None


class UnsupportedSchedulingSetting(NldBaseModel):
    """A dependency setting of a task that a scheduler cannot express.

    ``setting`` is ``rule`` or ``alignment``, ``value`` its value, and
    ``predecessors`` the predecessors it applies to.

    Example:
        >>> UnsupportedSchedulingSetting(
        ...     predecessors=["sales.load_rates"],
        ...     reason="kestra-2.1 cannot express the alignment 'previous_period'",
        ...     setting="alignment",
        ...     task="sales.report",
        ...     value="previous_period",
        ... ).render_line()
        "sales.report: kestra-2.1 cannot express the alignment 'previous_period'"
    """

    predecessors: list[str] = Field(default_factory=list)
    reason: str
    setting: str
    task: str
    value: str

    def render_line(self) -> str:
        """Render the setting as one line: the task, then the reason."""
        return f"{self.task}: {self.reason}"


def find_unsupported_settings(
    graph: SchedulingGraph,
    support: SchedulerSupport,
) -> list[UnsupportedSchedulingSetting]:
    """List the dependency settings of a graph a scheduler cannot express.

    For each flow-triggered task, its rule when the scheduler does not
    support it, then each of its alignments, its predecessors grouped by
    alignment, when the scheduler cannot express it, or only on calendars of
    other cadences. The cadence compared is the task's calendar cadence,
    else its derived cadence, and is not compared when unknown or on demand.
    The predecessors that are not scheduled count.

    Args:
        graph: A graph the ``SchedulingResolver`` resolved.
        support: What the scheduler declares it can express.

    Returns:
        The unsupported settings, sorted by task, setting and value.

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
        >>> [
        ...     finding.render_line()
        ...     for finding in find_unsupported_settings(
        ...         graph,
        ...         support=SchedulerSupport(
        ...             name="cron-only",
        ...             rules=[DependencyRule.ALL],
        ...             alignments=[],
        ...         ),
        ...     )
        ... ]
        ["sales.report: cron-only cannot express the rule 'any'"]
    """
    findings: list[UnsupportedSchedulingSetting] = []
    for node_id in graph.local_node_ids():
        rule = graph.get_rule(node_id)
        if rule is None:
            continue
        predecessor_ids = sorted(
            graph.upstream_node_ids(node_id) + graph.get_inactive_predecessors(node_id)
        )
        if rule not in support.rules:
            findings.append(
                UnsupportedSchedulingSetting(
                    predecessors=predecessor_ids,
                    reason=f"{support.name} cannot express the rule '{rule}'",
                    setting=RULE_SETTING,
                    task=node_id,
                    value=str(rule),
                )
            )
        findings.extend(
            _find_unsupported_alignments(
                graph,
                node_id=node_id,
                predecessor_ids=predecessor_ids,
                support=support,
            )
        )
    return sorted(
        findings,
        key=lambda finding: (finding.task, finding.setting, finding.value),
    )


def _find_unsupported_alignments(
    graph: SchedulingGraph,
    node_id: str,
    predecessor_ids: list[str],
    support: SchedulerSupport,
) -> list[UnsupportedSchedulingSetting]:
    """List the alignments of one task the scheduler cannot express."""
    calendar = graph.get_calendar(node_id)
    cadence = (
        calendar.cadence if calendar is not None else graph.get_derived_cadence(node_id)
    )
    findings: list[UnsupportedSchedulingSetting] = []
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
        if not aligned_ids:
            continue
        listed = ", ".join(aligned_ids)
        alignment_support = support.get_alignment_support(alignment)
        reason: str | None = None
        if alignment_support is None:
            reason = (
                f"{support.name} cannot express the alignment '{alignment}' "
                f"(predecessors: {listed})"
            )
        elif (
            alignment_support.calendar_cadences is not None
            and cadence not in _UNCHECKED_CADENCES
            and cadence not in alignment_support.calendar_cadences
        ):
            supported = ", ".join(
                str(supported_cadence)
                for supported_cadence in alignment_support.calendar_cadences
            )
            reason = (
                f"{support.name} expresses the alignment '{alignment}' only on "
                f"{supported} calendars, and the task's cadence is '{cadence}' "
                f"(predecessors: {listed})"
            )
        if reason is not None:
            findings.append(
                UnsupportedSchedulingSetting(
                    predecessors=aligned_ids,
                    reason=reason,
                    setting=ALIGNMENT_SETTING,
                    task=node_id,
                    value=str(alignment),
                )
            )
    return findings
