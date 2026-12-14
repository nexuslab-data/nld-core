import datetime
import json
import sys
import zoneinfo
from typing import Any, ClassVar

from nld.parameters import ExecutionParameterDefinition
from nld.scheduling.models import DependencyRule, ExpectedRun
from nld.scheduling.services import (
    ExpectedRunPlanner,
    SchedulingGraph,
    SchedulingResolver,
)
from nld.scheduling.services.graph import TRIGGER_KIND_ATTRIBUTE
from nld.service import EntityTypeNames
from nld.task.base import StandardTask

DEFAULT_PLAN_TIMEZONE = "UTC"
PLAN_DISPLAY_FORMATS = ["table", "json"]
PLAN_HEADERS = ["Tick", "Period", "Task", "Rule", "Depends on"]


class SchedulingPlanTask(StandardTask):
    """Show the runs nld expects over a date range, and what each depends on.

    The range runs from local midnight of ``from_date`` to local midnight
    after ``to_date``, both included as days, in the environment's
    scheduling timezone (UTC when it declares none). Each expected run shows
    its tick, the period it serves, its rule and the predecessor runs it
    depends on, keyed by period (``same_period``, ``previous_period``) or by
    the predecessor's last run (``since_last_run``). Without a task name,
    every scheduled task of the environment is planned. ``display_format``
    ``json`` writes the runs to stdout and nothing else. The environment is
    resolved with the precedence ``--env`` -> ``NLD__ENVIRONMENT`` ->
    ``environments.default``.
    """

    init_params: ClassVar[list[str | ExecutionParameterDefinition]] = [
        "from_date",
        "to_date",
        ExecutionParameterDefinition(name="name", mandatory=False),
        ExecutionParameterDefinition(name="namespace", mandatory=False),
        ExecutionParameterDefinition(name="environment", mandatory=False),
        ExecutionParameterDefinition(
            name="display_format",
            mandatory=False,
            default_value="table",
            allowed_values=PLAN_DISPLAY_FORMATS,
        ),
    ]
    run_params: ClassVar[list[str | ExecutionParameterDefinition]] = []

    def __init__(
        self,
        from_date: str,
        to_date: str,
        name: str | None = None,
        namespace: str | None = None,
        environment: str | None = None,
        display_format: str = "table",
        **kwargs: Any,
    ) -> None:
        """Parse the range and load the flows and the flow tasks.

        Raises:
            ValueError: If a date is not ``YYYY-MM-DD``, or ``to_date`` is
                before ``from_date``.
        """
        super().__init__(**kwargs)
        self.display_format = display_format
        self.environment = environment
        self.from_date = self._parse_date(
            from_date,
            option="--from",
        )
        self.name = name
        self.namespace = namespace
        self.to_date = self._parse_date(
            to_date,
            option="--to",
        )
        if self.to_date < self.from_date:
            raise ValueError(f"--to {self.to_date} is before --from {self.from_date}")
        self.execution_context.load_entities(
            entity_types=[
                EntityTypeNames.DATA_FLOW_DEFINITION,
                EntityTypeNames.FLOW_TASK,
            ],
        )

    def run(self, **kwargs: Any) -> bool:
        """Resolve the environment's graph, plan the range and show the runs."""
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
        zone = zoneinfo.ZoneInfo(timezone or DEFAULT_PLAN_TIMEZONE)
        planner = ExpectedRunPlanner(
            graph,
            start=self._local_midnight(
                self.from_date,
                zone=zone,
            ),
            end=self._local_midnight(
                self.to_date + datetime.timedelta(days=1),
                zone=zone,
            ),
        )
        node_id: str | None = None
        if self.name is None:
            runs = planner.plan()
        else:
            node_id = self.execution_context.entity_registry.get_flow_task(
                entity_key=self.name,
                namespace=self.namespace,
            ).id
            runs = planner.plan_task(node_id) if graph.has_node(node_id) else []

        if self.display_format == "json":
            self._emit_json(
                environment=environment,
                timezone=timezone,
                runs=runs,
            )
            return True
        if node_id is None:
            self._warn_cron_errors(graph=graph)
        elif not self._explain_named_task(
            graph=graph,
            node_id=node_id,
            environment=environment,
        ):
            return True
        self._display_runs(
            environment=environment,
            timezone=timezone,
            runs=runs,
        )
        return True

    def _explain_named_task(
        self,
        graph: SchedulingGraph,
        node_id: str,
        environment: str,
    ) -> bool:
        """Say why a named task has no run; return whether it has a calendar."""
        if not graph.has_node(node_id):
            self.log_info(
                f"Task '{node_id}' is not scheduled in environment '{environment}' "
                "(derived cadence: on_demand)."
            )
            return False
        if graph.get_calendar(node_id) is None:
            self.log_info(
                f"Task '{node_id}' has no calendar (derived cadence: "
                f"{graph.get_derived_cadence(node_id)}): nld plans no run for it."
            )
            return False
        return True

    def _warn_cron_errors(self, graph: SchedulingGraph) -> None:
        """Warn about each schedule node whose cron cannot be planned."""
        for node_id in graph.local_node_ids():
            if graph.get_node_attributes(node_id)[TRIGGER_KIND_ATTRIBUTE] != "schedule":
                continue
            cron_error = graph.get_cron_error(node_id)
            if cron_error is not None:
                self.log_warn(cron_error)

    def _display_runs(
        self,
        environment: str,
        timezone: str | None,
        runs: list[ExpectedRun],
    ) -> None:
        """Log the summary line, then the table of the expected runs."""
        shown_timezone = timezone or "UTC, no timezone declared"
        self.log_info(
            f"Expected runs from {self.from_date} to {self.to_date} in environment "
            f"'{environment}' ({shown_timezone}): {len(runs)} run(s)"
        )
        if not runs:
            return
        self.log_aligned_table(
            headers=PLAN_HEADERS,
            rows=[self._build_row(run) for run in runs],
        )

    def _emit_json(
        self,
        environment: str,
        timezone: str | None,
        runs: list[ExpectedRun],
    ) -> None:
        """Write the expected runs to stdout as JSON, and nothing else."""
        payload = {
            "environment": environment,
            "timezone": timezone or DEFAULT_PLAN_TIMEZONE,
            "from": self.from_date.isoformat(),
            "to": self.to_date.isoformat(),
            "runs": [run.model_dump(mode="json") for run in runs],
        }
        sys.stdout.write(
            json.dumps(
                payload,
                indent=2,
                ensure_ascii=False,
            )
            + "\n"
        )
        sys.stdout.flush()

    @staticmethod
    def _build_row(run: ExpectedRun) -> list[str]:
        """Build the table row of one expected run."""
        if run.rule is None:
            rule = "schedule"
        elif run.rule == DependencyRule.AT_LEAST:
            rule = f"at_least {run.min_satisfied}"
        else:
            rule = str(run.rule)
        dependencies = ", ".join(
            f"{dependency.task}[{dependency.period_key or 'since last run'}]"
            + (" (external)" if dependency.external else "")
            for dependency in run.dependencies
        )
        return [
            run.tick.isoformat(timespec="minutes"),
            run.period_key,
            run.task,
            rule,
            dependencies or "-",
        ]

    @staticmethod
    def _parse_date(value: str, option: str) -> datetime.date:
        """Parse a ``YYYY-MM-DD`` option value, naming the option when invalid."""
        try:
            return datetime.date.fromisoformat(value)
        except ValueError as error:
            raise ValueError(
                f"{option} '{value}' is not a date: expected YYYY-MM-DD"
            ) from error

    @staticmethod
    def _local_midnight(
        day: datetime.date,
        zone: zoneinfo.ZoneInfo,
    ) -> datetime.datetime:
        """Return the local midnight starting a day in a zone."""
        return datetime.datetime.combine(
            day,
            time=datetime.time(0),
            tzinfo=zone,
        )
