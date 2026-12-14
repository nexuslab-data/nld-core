import datetime

from pydantic import ConfigDict

from nld.flow.definition import NamespacedDataFlowDefinition
from nld.flow.execution import ExecutionStateManagerFactory, FlowExecutionInfo
from nld.flow.state.state_backend_connector_resolver import (
    build_effective_state_backend_connector_config_wrapper,
    build_state_backend_connector_wrapper,
)
from nld.flow.utils import FlowExecStatus
from nld.logging.logger import NldLoggable
from nld.pydantic import NldBaseModel
from nld.scheduling import (
    ExecutionPeriod,
    ExecutionPeriodResolver,
    NldExecutionPeriodError,
    RecordedPredecessorRun,
    SchedulingExecutionState,
    SchedulingGraph,
    SchedulingResolver,
    split_period_range,
)
from nld.service import EntityTypeNames
from nld.task.context import NldExecutionContext
from nld.utils import format_exception_chain
from nld.utils.datetime_util import get_current_datetime

_QUALIFYING_STATES: dict[str, SchedulingExecutionState] = {
    FlowExecStatus.SUCCEEDED: "SUCCESS",
    FlowExecStatus.SUCCEEDED_WITH_WARNING: "WARNING",
    FlowExecStatus.FAILED: "FAILED",
}


class _ResolvedScheduling(NldBaseModel):
    """The scheduling of the active environment, resolved once per process."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    environment: str
    graph: SchedulingGraph
    resolver: ExecutionPeriodResolver
    flows_by_id: dict[str, NamespacedDataFlowDefinition]


class ExecutionPeriodAssigner(NldLoggable):
    """Record the period each execution serves, from the project's scheduling.

    The period of a flow comes from the FlowTask that schedules it in the
    active environment (``NLD__ENVIRONMENT``, else the declared default),
    resolved by ``ExecutionPeriodResolver`` (ADR 0007). The runs its
    predecessors recorded are read from the execution history when they
    share the flow's state backend. The environment's scheduling is resolved
    on first use and reused for every flow of the process.

    ``assign`` never fails an execution: when the period cannot be
    determined, it logs a warning and records none. ``resolve_forced_periods``
    reads a ``--period`` argument and raises before any run.

    Example:
        >>> assigner = ExecutionPeriodAssigner(
        ...     execution_context=execution_context,
        ... )  # doctest: +SKIP
        >>> assigner.assign(
        ...     namespaced_data_flow_definition=flow,
        ...     flow_execution_info=info,
        ... )  # doctest: +SKIP
        >>> info.period_key  # doctest: +SKIP
        '2026-12-13'
    """

    def __init__(self, execution_context: NldExecutionContext) -> None:
        super().__init__()
        self._execution_context = execution_context
        self._is_scheduling_loaded = False
        self._scheduling: _ResolvedScheduling | None = None

    def assign(
        self,
        namespaced_data_flow_definition: NamespacedDataFlowDefinition,
        flow_execution_info: FlowExecutionInfo,
    ) -> None:
        """Set the period an execution serves on its info, when one applies.

        Never raises: an unexpected state logs a warning and records no
        period, and the execution goes on.
        """
        try:
            period = self._determine(
                namespaced_data_flow_definition=namespaced_data_flow_definition,
                flow_execution_info=flow_execution_info,
            )
        except Exception as error:
            self.log_warn(
                "Execution period not determined, none recorded: "
                f"{format_exception_chain(exception=error)}"
            )
            return
        if period is None:
            return
        flow_execution_info.period_key = period.period_key
        flow_execution_info.scheduled_at = period.scheduled_at
        self.log_info(f"Execution period: {period.describe()}")

    def resolve_forced_periods(
        self,
        namespaced_data_flow_definition: NamespacedDataFlowDefinition,
        period_argument: str,
    ) -> list[ExecutionPeriod]:
        """Return the periods a ``--period`` argument names for a flow.

        A single key gives one period, ``<from>..<to>`` every period of the
        range, both ends included.

        Raises:
            NldExecutionPeriodError: If the project has no FlowTask, the
                flow is not scheduled in the environment or by several
                tasks, or the argument does not fit the task.
        """
        scheduling = self._get_scheduling()
        if scheduling is None:
            raise NldExecutionPeriodError(
                "--period needs the flow's scheduling, and the project declares "
                "no FlowTask"
            )
        flow_id = namespaced_data_flow_definition.id
        node_id = self._find_node_id(
            scheduling=scheduling,
            flow_id=flow_id,
        )
        if node_id is None:
            raise NldExecutionPeriodError(
                f"Flow '{flow_id}' takes no --period: no active FlowTask schedules "
                f"it in environment '{scheduling.environment}'"
            )
        bounds = split_period_range(period_argument)
        if bounds is None:
            return [
                scheduling.resolver.resolve_forced(
                    node_id,
                    period_key=period_argument.strip(),
                ),
            ]
        return scheduling.resolver.expand_range(
            node_id,
            from_key=bounds[0],
            to_key=bounds[1],
        )

    def _determine(
        self,
        namespaced_data_flow_definition: NamespacedDataFlowDefinition,
        flow_execution_info: FlowExecutionInfo,
    ) -> ExecutionPeriod | None:
        """Return the period an execution serves, None when none applies."""
        scheduling = self._get_scheduling()
        if scheduling is None:
            return None
        flow_id = namespaced_data_flow_definition.id
        node_id = self._find_node_id(
            scheduling=scheduling,
            flow_id=flow_id,
        )
        if node_id is None:
            self.log_debug(
                f"No execution period: flow '{flow_id}' is not scheduled in "
                f"environment '{scheduling.environment}'"
            )
            return None
        period = scheduling.resolver.determine(
            node_id,
            started_at=flow_execution_info.started_at or get_current_datetime(),
            predecessor_runs=self._read_predecessor_runs(
                scheduling=scheduling,
                node_id=node_id,
                namespaced_data_flow_definition=namespaced_data_flow_definition,
            ),
        )
        if period is None:
            self.log_debug(
                f"No execution period: task '{node_id}' has no calendar and no "
                "daily, weekly or monthly frequency, or runs on demand"
            )
        return period

    def _get_scheduling(self) -> _ResolvedScheduling | None:
        """Return the active environment's scheduling, None without FlowTask.

        Resolved on first use, then cached. An environment that cannot be
        resolved raises, and is tried again on the next use.
        """
        if self._is_scheduling_loaded:
            return self._scheduling
        self._execution_context.load_entities(
            entity_types=[
                EntityTypeNames.DATA_FLOW_DEFINITION,
                EntityTypeNames.FLOW_TASK,
            ],
        )
        registry = self._execution_context.entity_registry
        if not registry.get_flow_task_dict():
            self.log_debug("No execution period: the project declares no FlowTask")
            self._is_scheduling_loaded = True
            return None
        environments = self._execution_context.project.environments
        environment = environments.resolve_name()
        timezone = environments.get_scheduling_timezone(environment)
        graph = SchedulingResolver(
            environment=environment,
            registry=registry,
            timezone=timezone,
        ).resolve()
        self._scheduling = _ResolvedScheduling(
            environment=environment,
            graph=graph,
            resolver=ExecutionPeriodResolver(
                graph=graph,
                timezone=timezone,
            ),
            flows_by_id={
                flow.id: flow
                for flow in registry.get_data_flow_definition_dict().values()
            },
        )
        self._is_scheduling_loaded = True
        return self._scheduling

    @staticmethod
    def _find_node_id(
        scheduling: _ResolvedScheduling,
        flow_id: str,
    ) -> str | None:
        """Return the task scheduling a flow, None when no task does.

        Raises:
            NldExecutionPeriodError: If several active tasks schedule it.
        """
        node_ids = scheduling.graph.find_node_ids_by_flow_id(flow_id)
        if len(node_ids) > 1:
            raise NldExecutionPeriodError(
                f"Flow '{flow_id}' is scheduled by several tasks in environment "
                f"'{scheduling.environment}': {', '.join(node_ids)}"
            )
        return node_ids[0] if node_ids else None

    def _shares_state_backend(
        self,
        namespaced_data_flow_definition: NamespacedDataFlowDefinition,
        other: NamespacedDataFlowDefinition,
    ) -> bool:
        """Whether two flows keep their execution history on the same backend.

        They do when their effective primary state backends name the same
        connection, profile and params.
        """
        config_wrapper = build_effective_state_backend_connector_config_wrapper(
            namespaced_data_flow_definition=namespaced_data_flow_definition,
            execution_context=self._execution_context,
        )
        other_config_wrapper = build_effective_state_backend_connector_config_wrapper(
            namespaced_data_flow_definition=other,
            execution_context=self._execution_context,
        )
        if config_wrapper is None or other_config_wrapper is None:
            return False
        return config_wrapper.primary == other_config_wrapper.primary

    def _read_predecessor_runs(
        self,
        scheduling: _ResolvedScheduling,
        node_id: str,
        namespaced_data_flow_definition: NamespacedDataFlowDefinition,
    ) -> dict[str, list[RecordedPredecessorRun]]:
        """Return the runs the readable constrained predecessors recorded.

        A predecessor is readable when its flow shares the state backend of
        the running flow. A run without period or start is left out.
        """
        profile_name: str | None = (
            self._execution_context.task_request.get_parameters().get(
                "profile_name",
            )
        )
        runs_by_id: dict[str, list[RecordedPredecessorRun]] = {}
        for predecessor_id in scheduling.resolver.constrained_predecessor_ids(node_id):
            predecessor_flow_id = scheduling.graph.get_flow_id(predecessor_id)
            predecessor_flow = (
                scheduling.flows_by_id.get(predecessor_flow_id)
                if predecessor_flow_id is not None
                else None
            )
            if predecessor_flow is None or not self._shares_state_backend(
                namespaced_data_flow_definition,
                other=predecessor_flow,
            ):
                continue
            state_backend_connector_wrapper = build_state_backend_connector_wrapper(
                namespaced_data_flow_definition=predecessor_flow,
                execution_context=self._execution_context,
                open_connection=True,
                override_profile_name=profile_name,
            )
            if state_backend_connector_wrapper is None:
                continue
            execution_backend_manager = (
                ExecutionStateManagerFactory().create_execution_backend_state_manager(
                    state_backend_connector=state_backend_connector_wrapper.primary,
                    flow_namespace=str(predecessor_flow.namespace),
                    flow_name=predecessor_flow.model.name,
                    data_flow_definition=predecessor_flow.model,
                )
            )
            history = execution_backend_manager.get_execution_history(
                with_steps=False,
            )
            runs_by_id[predecessor_id] = [
                RecordedPredecessorRun(
                    period_key=info.period_key,
                    started_at=_as_aware(info.started_at),
                    state=_QUALIFYING_STATES[info.execution_status],
                )
                for info in history.executions
                if info.period_key is not None
                and info.started_at is not None
                and info.execution_status in _QUALIFYING_STATES
            ]
        return runs_by_id


def _as_aware(moment: datetime.datetime) -> datetime.datetime:
    """Return an instant read back from a backend, naive ones taken as UTC."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        return moment.replace(tzinfo=datetime.UTC)
    return moment
