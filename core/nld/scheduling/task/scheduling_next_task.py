import datetime
from typing import Any, ClassVar

from nld.parameters import ExecutionParameterDefinition
from nld.scheduling.calendar import ScheduleCalendar, parse_portable_cron
from nld.scheduling.scheduling_exceptions import NldSchedulingCronError
from nld.scheduling.services import SchedulingGraph, SchedulingResolver
from nld.scheduling.services.graph import (
    CRON_ATTRIBUTE,
    NAMESPACE_ATTRIBUTE,
    TASK_NAME_ATTRIBUTE,
    TRIGGER_KIND_ATTRIBUTE,
)
from nld.service import EntityTypeNames
from nld.task.base import StandardTask
from nld.utils.datetime_util import get_current_datetime

DEFAULT_NEXT_TICK_COUNT = 5
NEXT_TICKS_HEADERS = ["Namespace", "Task", "Tick", "Period"]


class SchedulingNextTask(StandardTask):
    """Show the next ticks of scheduled tasks, with the period each serves.

    Without a task name, every schedule-triggered task of the environment
    is listed, ``count`` ticks each, in the environment's scheduling
    timezone (UTC when it declares none). With a task name, a flow-triggered
    task shows the ticks of the calendar it inherits from its predecessors.
    The environment is resolved with the precedence ``--env`` ->
    ``NLD__ENVIRONMENT`` -> ``environments.default``.
    """

    init_params: ClassVar[list[str | ExecutionParameterDefinition]] = [
        ExecutionParameterDefinition(name="name", mandatory=False),
        ExecutionParameterDefinition(name="namespace", mandatory=False),
        ExecutionParameterDefinition(
            name="count",
            mandatory=False,
            data_type="int",
        ),
        ExecutionParameterDefinition(name="environment", mandatory=False),
    ]
    run_params: ClassVar[list[str | ExecutionParameterDefinition]] = []

    def __init__(
        self,
        name: str | None = None,
        namespace: str | None = None,
        count: int = DEFAULT_NEXT_TICK_COUNT,
        environment: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.count = count
        self.environment = environment
        self.name = name
        self.namespace = namespace
        self.execution_context.load_entities(
            entity_types=[
                EntityTypeNames.DATA_FLOW_DEFINITION,
                EntityTypeNames.FLOW_TASK,
            ],
        )

    def run(self, **kwargs: Any) -> bool:
        """Resolve the environment's graph and show the next ticks.

        Raises:
            NldSchedulingCronError: If the named task's cron is outside the
                portable subset.
        """
        environments = self.execution_context.project.environments
        environment = environments.resolve_name(
            requested=self.environment,
        )
        timezone = environments.get_scheduling_timezone(environment)
        graph = SchedulingResolver(
            environment=environment,
            registry=self.execution_context.entity_registry,
            timezone=timezone,
        ).resolve()
        now = get_current_datetime()
        if self.name is None:
            self._display_all_schedules(
                graph=graph,
                environment=environment,
                timezone=timezone,
                now=now,
            )
        else:
            self._display_named_task(
                graph=graph,
                environment=environment,
                now=now,
            )
        return True

    def _display_all_schedules(
        self,
        graph: SchedulingGraph,
        environment: str,
        timezone: str | None,
        now: datetime.datetime,
    ) -> None:
        """Show the next ticks of every schedule-triggered task."""
        schedule_node_ids = [
            node_id
            for node_id in graph.local_node_ids()
            if graph.get_node_attributes(node_id)[TRIGGER_KIND_ATTRIBUTE] == "schedule"
        ]
        if not schedule_node_ids:
            self.log_info(f"No schedule-triggered task in environment '{environment}'")
            return
        shown_timezone = timezone or "UTC, no timezone declared"
        self.log_info(
            f"Next {self.count} tick(s) per schedule-triggered task in environment "
            f"'{environment}' ({shown_timezone})"
        )
        rows: list[list[str]] = []
        for node_id in schedule_node_ids:
            cron_error = graph.get_cron_error(node_id)
            calendar = graph.get_calendar(node_id)
            if cron_error is not None or calendar is None:
                self.log_warn(cron_error or f"Task '{node_id}' has no calendar")
                continue
            rows.extend(
                self._build_rows(
                    graph=graph,
                    node_id=node_id,
                    calendar=calendar,
                    now=now,
                )
            )
        self.log_aligned_table(
            headers=NEXT_TICKS_HEADERS,
            rows=rows,
        )

    def _display_named_task(
        self,
        graph: SchedulingGraph,
        environment: str,
        now: datetime.datetime,
    ) -> None:
        """Show the next ticks of the task named by ``--name``."""
        flow_task = self.execution_context.entity_registry.get_flow_task(
            entity_key=self.name or "",
            namespace=self.namespace,
        )
        node_id = flow_task.id
        if not graph.has_node(node_id):
            self.log_info(
                f"Task '{node_id}' is not scheduled in environment '{environment}' "
                "(derived cadence: on_demand)."
            )
            return
        if graph.get_cron_error(node_id) is not None:
            cron = graph.get_node_attributes(node_id)[CRON_ATTRIBUTE]
            try:
                parse_portable_cron(cron)
            except NldSchedulingCronError as error:
                raise NldSchedulingCronError(
                    cron=cron,
                    reason=error.reason,
                    task_id=node_id,
                ) from error
        calendar = graph.get_calendar(node_id)
        if calendar is None:
            self.log_info(
                f"Task '{node_id}' is flow-triggered and has no calendar "
                f"(derived cadence: {graph.get_derived_cadence(node_id)})."
            )
            return
        if graph.get_node_attributes(node_id)[TRIGGER_KIND_ATTRIBUTE] == "flow":
            self.log_info(
                f"Task '{node_id}' is flow-triggered: ticks and periods of the "
                f"calendar inherited from '{calendar.source_task}'."
            )
        self.log_aligned_table(
            headers=NEXT_TICKS_HEADERS,
            rows=self._build_rows(
                graph=graph,
                node_id=node_id,
                calendar=calendar,
                now=now,
            ),
        )

    def _build_rows(
        self,
        graph: SchedulingGraph,
        node_id: str,
        calendar: ScheduleCalendar,
        now: datetime.datetime,
    ) -> list[list[str]]:
        """Build one row per next tick of a node, chained from now."""
        attributes = graph.get_node_attributes(node_id)
        rows: list[list[str]] = []
        tick = now
        for _ in range(self.count):
            tick = calendar.next_tick(tick)
            rows.append(
                [
                    attributes[NAMESPACE_ATTRIBUTE],
                    attributes[TASK_NAME_ATTRIBUTE],
                    tick.isoformat(timespec="minutes"),
                    calendar.period_key(tick),
                ]
            )
        return rows
