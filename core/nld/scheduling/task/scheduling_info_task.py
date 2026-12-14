from typing import Any, ClassVar

from nld.parameters import ExecutionParameterDefinition
from nld.scheduling.calendar import ScheduleCadence, is_cadence_below_declared
from nld.scheduling.models import EnvironmentScheduling, ScheduleTrigger
from nld.scheduling.scheduling_exceptions import NldSchedulingError
from nld.scheduling.services import (
    SchedulingGraph,
    SchedulingPolicy,
    SchedulingResolver,
    describe_cadence,
    describe_calendar,
    describe_dependency_rule,
)
from nld.service import EntityTypeNames
from nld.task.base import StandardTask

BELOW_DECLARED_MARK = " \u26a0"


class SchedulingInfoTask(StandardTask):
    """Display everything declared for one scheduled flow task.

    Covers the scheduled flow, the intended frequency, the effective retry
    budget with where it comes from, the free-form params, and the per
    environment triggers, with the alignment a predecessor overrides. For
    each environment it also shows, for a flow-triggered task, which
    predecessor runs it waits for in words (``after all 2 predecessors,
    same day``), then the calendar nld derives, in the environment's
    scheduling timezone, and the derived cadence next to the declared
    frequency, marked when the task runs less often than it declares.
    Deriving them resolves the scheduling graph of each environment the
    task lists, over the whole project.
    """

    init_params: ClassVar[list[str | ExecutionParameterDefinition]] = [
        "name",
        ExecutionParameterDefinition(name="namespace", mandatory=False),
    ]
    run_params: ClassVar[list[str | ExecutionParameterDefinition]] = []

    def __init__(
        self,
        name: str,
        namespace: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.execution_context.load_entities(
            entity_types=[
                EntityTypeNames.DATA_FLOW_DEFINITION,
                EntityTypeNames.FLOW_TASK,
            ],
        )
        registry = self.execution_context.entity_registry
        self.namespaced_flow_task = registry.get_flow_task(
            entity_key=name,
            namespace=namespace,
        )
        self.task_namespace = str(self.namespaced_flow_task.namespace)
        self.flow_task = self.namespaced_flow_task.model
        self._policy = SchedulingPolicy(
            self.execution_context.project.scheduling_namespace_config,
        )
        self._graphs: dict[str, SchedulingGraph] = {}
        self._graph_errors: dict[str, str] = {}

    def run(self, **kwargs: Any) -> bool:
        """Display the scheduled flow task's declaration."""
        self._display_header()
        self._display_retry_policy()
        self._display_alerting()
        self._display_params()
        self._display_environments()
        return True

    def _display_header(self) -> None:
        """Display the task header and the flow it schedules."""
        title_lines = [f"Scheduled Flow Task: {self.flow_task.name}"]
        title_lines.append(f"Namespace: {self.task_namespace}")
        title_lines.append(f"Flow: {self.flow_task.flow}")
        frequency = self.flow_task.frequency
        title_lines.append(f"Frequency: {frequency if frequency else '(not set)'}")
        self.log_section_header(*title_lines)
        self.log_empty_line()

    def _display_retry_policy(self) -> None:
        """Display the effective retry budget and which declaration set it."""
        resolved = self._policy.resolve_max_attempts(
            flow_task=self.namespaced_flow_task,
        )

        self.log_info("Retry policy:")
        self.log_separator_line()
        self.log_info(f"  Max attempts: {resolved.value}")
        self.log_info(f"  Source: {resolved.origin}")
        self.log_info(
            "  (the count includes the first attempt: 1 means no retry)",
        )
        self.log_separator_line()
        self.log_empty_line()

    def _display_alerting(self) -> None:
        """Display the effective alerting settings and where they come from."""
        resolved = self._policy.resolve_alerting(flow_task=self.namespaced_flow_task)

        self.log_info("Alerting:")
        self.log_separator_line()
        config = resolved.config
        if config is None:
            self.log_info("  (none: this task raises no alert)")
        elif not config.enabled:
            self.log_info("  disabled")
        else:
            self.log_info(f"  transports: {', '.join(config.transports)}")
            self.log_info(f"  alert_on: {', '.join(config.alert_on)}")
            self.log_info(
                "  alert_after_consecutive_failures: "
                f"{config.alert_after_consecutive_failures} "
                "(declared, not applied yet)",
            )
            for name in config.transports:
                for key, value in sorted(config.settings_for(name).items()):
                    self.log_info(f"  {name}.{key}: {value}")
        self.log_info(f"  Source: {resolved.origin}")
        self.log_separator_line()
        self.log_empty_line()

    def _display_params(self) -> None:
        """Display the task's free-form params."""
        params = self.flow_task.params
        self.log_info(f"Params: {len(params)}")
        self.log_separator_line()
        for key in sorted(params):
            self.log_info(f"  - {key}: {params[key]}")
        self.log_separator_line()
        self.log_empty_line()

    def _display_environments(self) -> None:
        """Display the per-environment scheduling declarations."""
        environments = self.flow_task.environments
        self.log_info(f"Environments: {len(environments)}")
        self.log_separator_line()

        for name in sorted(environments):
            env_scheduling = environments[name]
            active = "active" if self.flow_task.is_active_in(name) else "inactive"
            self.log_info(f"  - {name} ({active})")
            self._display_environment_trigger(env_scheduling=env_scheduling)
            self._display_environment_rule(environment=name)
            self._display_environment_calendar(environment=name)
            frequency = env_scheduling.frequency
            if frequency is not None:
                self.log_info(f"      frequency  : {frequency}")
            if env_scheduling.params:
                self.log_info(f"      params     : {env_scheduling.params}")

        self.log_separator_line()
        self.log_empty_line()

    def _display_environment_trigger(
        self,
        env_scheduling: EnvironmentScheduling,
    ) -> None:
        """Display one environment's trigger, cron or predecessors."""
        trigger = env_scheduling.trigger
        if trigger is None:
            self.log_info("      trigger    : (none)")
            return
        if isinstance(trigger, ScheduleTrigger):
            self.log_info(f"      trigger    : schedule, cron {trigger.cron}")
            return
        predecessors = trigger.get_all_predecessors()
        self.log_info(f"      trigger    : flow, {len(predecessors)} predecessor(s)")
        for predecessor in predecessors:
            scope = "external" if predecessor.external else "local"
            if predecessor.alignment is not None:
                scope = f"{scope}, alignment {predecessor.alignment}"
            self.log_info(f"        * {predecessor.name} ({scope})")

    def _display_environment_rule(self, environment: str) -> None:
        """Display which predecessor runs a flow-triggered task waits for.

        Nothing is shown when the graph cannot be resolved or the task is not
        scheduled there: the calendar line already says why.
        """
        graph = self._get_graph(environment)
        node_id = self.namespaced_flow_task.id
        if graph is None or not graph.has_node(node_id):
            return
        wording = describe_dependency_rule(
            graph,
            node_id=node_id,
        )
        if wording is not None:
            self.log_info(f"      rule       : {wording}")

    def _display_environment_calendar(self, environment: str) -> None:
        """Display one environment's derived calendar and cadence."""
        graph = self._get_graph(environment)
        if graph is None:
            self.log_info(
                f"      calendar   : unavailable: {self._graph_errors[environment]}"
            )
            return
        node_id = self.namespaced_flow_task.id
        derived = ScheduleCadence.ON_DEMAND
        if graph.has_node(node_id):
            derived = graph.get_derived_cadence(node_id)
        self.log_info(
            "      calendar   : "
            + describe_calendar(
                graph,
                node_id=node_id,
                derived=derived,
            )
        )
        declared = self.flow_task.resolved_frequency(environment)
        mark = (
            BELOW_DECLARED_MARK
            if is_cadence_below_declared(
                derived,
                declared=declared,
            )
            else ""
        )
        cadence = describe_cadence(
            derived,
            declared=declared,
        )
        self.log_info(f"      cadence    : {cadence}{mark}")

    def _get_graph(self, environment: str) -> SchedulingGraph | None:
        """Resolve an environment's graph once, None when resolution fails.

        A broken scheduling elsewhere in the project must not hide this
        task's declaration, so the error is kept for display instead.
        """
        if environment in self._graphs:
            return self._graphs[environment]
        if environment in self._graph_errors:
            return None
        environments = self.execution_context.project.environments
        try:
            graph = SchedulingResolver(
                environment=environment,
                registry=self.execution_context.entity_registry,
                timezone=environments.get_scheduling_timezone(environment),
            ).resolve()
        except NldSchedulingError as error:
            self._graph_errors[environment] = str(error)
            return None
        self._graphs[environment] = graph
        return graph
