import datetime
import tempfile
from typing import Any, cast

from nld.connector.base.connector import SQLDataConnector
from nld.docs.models import DocsFlowSummary, ProjectSnapshot
from nld.docs.schedule_description import collect_next_runs
from nld.docs.state.connectors import (
    StateConnectorPool,
    StateConnectorUnavailableError,
)
from nld.docs.state.errors import categorise_backend_error
from nld.docs.state.models import (
    RUN_OUTCOME_FAILED,
    RUN_OUTCOME_INTERRUPTED,
    RUN_OUTCOME_RUNNING,
    RUN_OUTCOME_SUCCEEDED,
    RUN_OUTCOME_WARNING,
    SLA_STATUS_FAILED,
    SLA_STATUS_INTERRUPTED,
    SLA_STATUS_LATE,
    SLA_STATUS_NEVER_RUN,
    SLA_STATUS_ON_TIME,
    SLA_STATUS_PAUSED,
    SLA_STATUS_RUNNING,
    SLA_STATUS_UNKNOWN,
    STATE_STATUS_OK,
    STATE_STATUS_UNAVAILABLE,
    DocsBackendState,
    DocsFlowDeploymentState,
    DocsFlowExecutionState,
    DocsFlowRun,
    DocsFlowSlaState,
    DocsLiveState,
    DocsStateSection,
    DocsStructureDeploymentState,
    DocsStructureFreshnessState,
)
from nld.docs.state.target import DocsStateTarget
from nld.flow.config import ConnectorConfig
from nld.flow.definition.flow_definition import NamespacedDataFlowDefinition
from nld.flow.deploy import (
    FlowDeployMetadataManager,
    compute_flow_yaml_hash,
)
from nld.flow.execution import (
    ExecutionBackendReader,
    ExecutionStateManagerFactory,
    FlowExecutionInfo,
    FlowExecutionRecord,
    read_record_from_manager,
)
from nld.flow.state.state_backend_connector_resolver import (
    StateBackendConnector,
    build_effective_state_backend_connector_config_wrapper,
)
from nld.flow.utils.flow_execution_params import FlowExecStatus
from nld.scheduling import ExecutionFrequency
from nld.service import EntityTypeNames
from nld.structure.deploy import (
    StructureMetadataBackendManager,
    compute_structure_hash,
)
from nld.task.context import NldExecutionContext

SLA_TOLERANCE_RATIO: float = 1.5

# How far back the history goes. Run durations, success rates and the period
# views of #760 need a quarter of history, as decided on #760.
DEFAULT_HISTORY_DAYS: int = 90

# The runs the docs read per flow. A thousand cover a daily flow's 90 days and
# an hourly flow's 41; the execution reader keeps its own default (30) for its
# other callers.
DEFAULT_HISTORY_RUNS: int = 1000

# A run that has not written its end after this long is taken for killed. One
# that really lasts longer reads as interrupted until it ends, then corrects
# itself; the opposite default would show a dead run as running for ever.
RUNNING_MAX_AGE: datetime.timedelta = datetime.timedelta(hours=24)

# An error reaches the page once per run of the history, stack trace included.
MAX_ERROR_LENGTH: int = 2000

NO_EXECUTION_MESSAGE: str = "No execution recorded yet."

_OUTCOME_BY_STATUS: dict[str, str] = {
    FlowExecStatus.SUCCEEDED.value: RUN_OUTCOME_SUCCEEDED,
    FlowExecStatus.SUCCEEDED_WITH_WARNING.value: RUN_OUTCOME_WARNING,
    FlowExecStatus.FAILED.value: RUN_OUTCOME_FAILED,
}


# The outcomes that decide the SLA on their own; after a success the age does.
_SLA_STATUS_BY_OUTCOME: dict[str, str] = {
    RUN_OUTCOME_FAILED: SLA_STATUS_FAILED,
    RUN_OUTCOME_INTERRUPTED: SLA_STATUS_INTERRUPTED,
    RUN_OUTCOME_RUNNING: SLA_STATUS_RUNNING,
}


def _age_seconds(
    moment: datetime.datetime | None,
    now: datetime.datetime,
) -> float | None:
    """Return the age of a timestamp in seconds, naive timestamps included."""
    if moment is None:
        return None
    reference = now if moment.tzinfo is not None else now.replace(tzinfo=None)
    return (reference - moment).total_seconds()


def expected_interval_seconds(frequency_value: str | None) -> int | None:
    """Return the cadence interval a declared frequency implies, if any."""
    if frequency_value is None:
        return None
    try:
        frequency = ExecutionFrequency(frequency_value)
    except ValueError:
        return None
    return frequency.expected_interval_seconds


def classify_run_outcome(
    info: FlowExecutionInfo,
    now: datetime.datetime,
    is_latest: bool,
) -> str:
    """Tell what became of one recorded execution.

    An execution writes its header without a status when it starts and
    completes it at the end. Without an end it is still running, unless it
    was killed first (out of memory, evicted pod), which is certain once a
    newer run of the flow exists or the run is older than any run lasts.
    """
    outcome = _OUTCOME_BY_STATUS.get((info.execution_status or "").upper())
    if outcome is not None:
        return outcome
    age = _age_seconds(moment=info.started_at, now=now)
    if is_latest and age is not None and age <= RUNNING_MAX_AGE.total_seconds():
        return RUN_OUTCOME_RUNNING
    return RUN_OUTCOME_INTERRUPTED


def _duration_seconds(info: FlowExecutionInfo) -> float | None:
    """Return how long a completed execution took."""
    if info.started_at is None or info.ended_at is None:
        return None
    return (info.ended_at - info.started_at).total_seconds()


def _shorten(text: str | None) -> str | None:
    """Cut a recorded error to what a page can carry once per run."""
    if text is None or len(text) <= MAX_ERROR_LENGTH:
        return text
    return text[:MAX_ERROR_LENGTH] + "…"


class LiveStateCollector:
    """Reads the running system's state for the docs UI.

    Every read is best effort: a section that cannot be reached reports
    itself unavailable with the reason, and the UI keeps rendering the
    repository-only view.
    """

    def __init__(
        self,
        execution_context: NldExecutionContext,
        snapshot: ProjectSnapshot,
        environment: str | None = None,
        connection_profile: str | None = None,
        runs_per_flow: int = DEFAULT_HISTORY_RUNS,
    ) -> None:
        self.execution_context = execution_context
        self.snapshot = snapshot
        self.target = DocsStateTarget(
            environment=environment,
            connection_profile=connection_profile,
        )
        self.environment = environment
        self.runs_per_flow = runs_per_flow

    @classmethod
    def for_environment(
        cls,
        execution_context: NldExecutionContext,
        snapshot: ProjectSnapshot,
        environment: str | None = None,
        profile_name: str | None = None,
        runs_per_flow: int | None = None,
    ) -> "LiveStateCollector":
        """Build the collector of what ``--env`` and ``--profile-name`` name.

        Raises when the project does not declare that environment: reading
        the default database instead would answer another question.
        """
        target = DocsStateTarget.resolve(
            environments=execution_context.project.environments,
            environment=environment,
            profile_name=profile_name,
        )
        return cls(
            execution_context=execution_context,
            snapshot=snapshot,
            environment=target.environment,
            connection_profile=target.connection_profile,
            runs_per_flow=runs_per_flow or DEFAULT_HISTORY_RUNS,
        )

    def collect(self) -> DocsLiveState:
        """Collect every state section, never raising on a backend failure.

        The connector resolution reads the *current* execution context, which
        is unset in a request thread of the server and is the catalog's own
        one while a platform is built. The collector therefore always runs in
        the context of the project it describes, and puts back the one it
        found.
        """
        previous = NldExecutionContext.get_current()
        if previous is self.execution_context:
            return self._collect()
        try:
            with self.execution_context:
                return self._collect()
        finally:
            if previous is not None:
                previous.set_current()

    def _collect(self) -> DocsLiveState:
        """Collect every section, with the execution context set."""
        now = datetime.datetime.now(tz=datetime.UTC)
        state = DocsLiveState(
            collected_at=now,
            environment=self.environment,
            connection_profile=self.target.profile_label,
            history_days=DEFAULT_HISTORY_DAYS,
        )
        # Planned before any connection: a backend that does not answer
        # must not cost the page its next runs.
        state.next_runs = collect_next_runs(
            flows=self.snapshot.flows,
            after=now,
            environment=self.environment,
        )

        with StateConnectorPool(
            execution_context=self.execution_context,
            profile_name=self.target.connection_profile,
        ) as connectors:
            metadata_connector = self._collect_backend(
                state=state,
                connectors=connectors,
            )
            if metadata_connector is not None:
                self._collect_deployments(
                    state=state,
                    metadata_connector=metadata_connector,
                )
            self._collect_executions(
                state=state,
                connectors=connectors,
                now=now,
            )
        state.available = (
            state.backend.section.status == STATE_STATUS_OK
            or state.execution_section.status == STATE_STATUS_OK
        )
        if not state.available:
            state.message = (
                "No backend could be reached; the project view below is built "
                "from the repository alone."
            )
        return state

    def _collect_backend(
        self,
        state: DocsLiveState,
        connectors: StateConnectorPool,
    ) -> SQLDataConnector[Any] | None:
        """Open the metadata backend declared by the project, if any."""
        connection_name = self.snapshot.project.metadata_backend_connector
        if connection_name is None:
            state.backend = DocsBackendState(
                section=DocsStateSection(
                    status=STATE_STATUS_UNAVAILABLE,
                    message=(
                        "The project declares no metadata_backend_connector, so "
                        "no deployment state can be read."
                    ),
                ),
            )
            return None

        try:
            connector = cast(
                "SQLDataConnector[Any]",
                connectors.get(connection_name=connection_name),
            )
            metadata_schema = connector.get_active_schema()
        except Exception as error:  # noqa: BLE001 - every backend failure degrades
            message = (
                str(error)
                if isinstance(error, StateConnectorUnavailableError)
                else categorise_backend_error(error=error)
            )
            state.backend = DocsBackendState(
                section=DocsStateSection(
                    status=STATE_STATUS_UNAVAILABLE,
                    message=message,
                ),
                connection_name=connection_name,
            )
            return None

        state.backend = DocsBackendState(
            section=DocsStateSection(status=STATE_STATUS_OK),
            connection_name=connection_name,
            connector_type=self._connector_type(connection_name=connection_name),
            metadata_schema=metadata_schema,
        )
        if metadata_schema is None:
            state.backend.section = DocsStateSection(
                status=STATE_STATUS_UNAVAILABLE,
                message=(
                    "The metadata backend connection has no schema configured, "
                    "so its tables cannot be located."
                ),
            )
            return None
        return connector

    def _connector_type(
        self,
        connection_name: str,
    ) -> str | None:
        """Return the declared type of a connection, from the snapshot."""
        for connection in self.snapshot.project.connections:
            if connection.name == connection_name:
                return connection.connector_type
        return None

    def _collect_deployments(
        self,
        state: DocsLiveState,
        metadata_connector: SQLDataConnector[Any],
    ) -> None:
        """Compare what is deployed with what the repository declares."""
        metadata_schema = state.backend.metadata_schema
        if metadata_schema is None:
            return

        try:
            structure_manager = StructureMetadataBackendManager(
                metadata_connector=metadata_connector,
            )
            structure_rows = structure_manager.read_all_state_rows(
                metadata_schema=metadata_schema,
            )
            flow_manager = FlowDeployMetadataManager(
                connector=metadata_connector,
            )
            flow_rows = flow_manager.get_all_deployed_flows(
                metadata_schema=metadata_schema,
            )
        except Exception as error:  # noqa: BLE001 - a missing table degrades too
            state.deployment_section = DocsStateSection(
                status=STATE_STATUS_UNAVAILABLE,
                message=categorise_backend_error(error=error),
            )
            return

        registry = self.execution_context.entity_registry
        structure_states: list[DocsStructureDeploymentState] = []
        for structure_summary in self.snapshot.structures:
            namespaced = registry.get_structure(
                entity_key=structure_summary.entity_key,
                namespace=structure_summary.namespace,
            )
            repository_hash = compute_structure_hash(structure=namespaced.model)
            row = structure_rows.get(
                (structure_summary.namespace, structure_summary.name)
            )
            structure_states.append(
                DocsStructureDeploymentState(
                    structure_id=structure_summary.node_id,
                    namespace=structure_summary.namespace,
                    structure_name=structure_summary.name,
                    deployed_at=row.deployed_at if row is not None else None,
                    deployment_id=row.deployment_id if row is not None else None,
                    deployed_hash=row.structure_hash if row is not None else None,
                    repository_hash=repository_hash,
                    drift=(row is not None and row.structure_hash != repository_hash),
                    deployed=row is not None,
                )
            )

        flow_states: list[DocsFlowDeploymentState] = []
        for flow_summary in self.snapshot.flows:
            namespaced_flow = registry.get_data_flow_definition(
                entity_key=flow_summary.entity_key,
                namespace=flow_summary.namespace,
            )
            repository_hash = compute_flow_yaml_hash(
                flow_definition=namespaced_flow.model,
            )
            row_flow = flow_rows.get(flow_summary.node_id)
            flow_states.append(
                DocsFlowDeploymentState(
                    flow_id=flow_summary.node_id,
                    namespace=flow_summary.namespace,
                    flow_name=flow_summary.name,
                    deployed_at=row_flow.deployed_at if row_flow is not None else None,
                    deployment_id=(
                        row_flow.deployment_id if row_flow is not None else None
                    ),
                    deployed_yaml_hash=(
                        row_flow.flow_yaml_hash if row_flow is not None else None
                    ),
                    repository_yaml_hash=repository_hash,
                    drift=(
                        row_flow is not None
                        and row_flow.flow_yaml_hash != repository_hash
                    ),
                    deployed=row_flow is not None,
                )
            )

        state.structure_deployments = structure_states
        state.flow_deployments = flow_states
        state.deployment_section = DocsStateSection(status=STATE_STATUS_OK)

    def _collect_executions(
        self,
        state: DocsLiveState,
        connectors: StateConnectorPool,
        now: datetime.datetime,
    ) -> None:
        """Read the executions of every flow that tracks its state."""
        registry = self.execution_context.entity_registry
        registry_loaded = EntityTypeNames.DATA_FLOW_DEFINITION in registry.entities
        if not registry_loaded:
            state.execution_section = DocsStateSection(
                status=STATE_STATUS_UNAVAILABLE,
                message="No flow definition is loaded.",
            )
            return

        # One SQL backend usually serves every flow of a project, so its
        # records are read once for all of them, or fail once for all.
        bulk_records: dict[str, dict[tuple[str, str], FlowExecutionRecord] | str] = {}
        executions: list[DocsFlowExecutionState] = []
        # The SQL backends then return only the runs the period shows, plus
        # the latest run of each flow. The period filter of the execution
        # state still applies, to that latest run and to the file backends.
        history_start = now - datetime.timedelta(days=DEFAULT_HISTORY_DAYS)
        for flow_summary in self.snapshot.flows:
            namespaced_flow = registry.get_data_flow_definition(
                entity_key=flow_summary.entity_key,
                namespace=flow_summary.namespace,
            )
            config_wrapper = build_effective_state_backend_connector_config_wrapper(
                namespaced_data_flow_definition=namespaced_flow,
                execution_context=self.execution_context,
            )
            if config_wrapper is None:
                continue
            try:
                record = self._read_record(
                    flow=namespaced_flow,
                    config=config_wrapper.primary,
                    connectors=connectors,
                    bulk_records=bulk_records,
                    history_start=history_start,
                )
            except StateConnectorUnavailableError as error:
                executions.append(
                    DocsFlowExecutionState(
                        flow_id=flow_summary.node_id,
                        message=str(error),
                    )
                )
                continue
            except Exception as error:  # noqa: BLE001 - one flow must not break all
                executions.append(
                    DocsFlowExecutionState(
                        flow_id=flow_summary.node_id,
                        message=categorise_backend_error(error=error),
                    )
                )
                continue
            executions.append(
                self._build_execution_state(
                    flow_summary=flow_summary,
                    record=record,
                    now=now,
                )
            )

        reached_any = any(execution.reached for execution in executions)
        state.executions = executions
        state.execution_section = DocsStateSection(
            status=STATE_STATUS_OK if reached_any else STATE_STATUS_UNAVAILABLE,
            message=(
                None if reached_any else "No flow state backend could be reached."
            ),
        )
        state.sla = self._build_sla(
            executions=executions,
            now=now,
        )
        state.freshness = self._build_freshness(
            executions=executions,
            now=now,
        )

    def _read_record(
        self,
        flow: NamespacedDataFlowDefinition,
        config: ConnectorConfig,
        connectors: StateConnectorPool,
        bulk_records: dict[str, dict[tuple[str, str], FlowExecutionRecord] | str],
        history_start: datetime.datetime,
    ) -> FlowExecutionRecord:
        """Read one flow's executions, from the shared read when there is one."""
        connector = connectors.get(
            connection_name=config.connector,
            pinned_profile_name=config.profile_name,
        )
        flow_key = (str(flow.namespace), flow.model.name)
        if not isinstance(connector, SQLDataConnector):
            return self._read_record_from_files(
                flow=flow,
                connector=StateBackendConnector(
                    data_connector=connector,
                    config=config,
                ),
            )

        schema_name = config.params.get("schema_name") or connector.get_active_schema()
        if schema_name is None:
            raise StateConnectorUnavailableError(
                "The state backend connection has no schema configured."
            )
        bulk_key = f"{config.connector}/{config.profile_name}/{schema_name}"
        if bulk_key not in bulk_records:
            try:
                bulk_records[bulk_key] = ExecutionBackendReader(
                    connector=connector,
                    schema_name=schema_name,
                ).read(
                    runs_per_flow=self.runs_per_flow,
                    started_since=history_start,
                )
            except Exception as error:  # noqa: BLE001 - reported on every flow it serves
                bulk_records[bulk_key] = categorise_backend_error(error=error)
        records = bulk_records[bulk_key]
        if isinstance(records, str):
            raise StateConnectorUnavailableError(records)
        return records.get(flow_key, FlowExecutionRecord())

    def _read_record_from_files(
        self,
        flow: NamespacedDataFlowDefinition,
        connector: StateBackendConnector,
    ) -> FlowExecutionRecord:
        """Read one flow whose state backend is a file or object storage."""
        with tempfile.TemporaryDirectory(prefix="nld-docs-state-") as local_state_dir:
            manager = (
                ExecutionStateManagerFactory().create_execution_backend_state_manager(
                    state_backend_connector=connector,
                    flow_namespace=str(flow.namespace),
                    flow_name=flow.model.name,
                    data_flow_definition=flow.model,
                    local_state_dir=local_state_dir,
                )
            )
            return read_record_from_manager(
                manager=manager,
                runs_per_flow=self.runs_per_flow,
            )

    def _build_execution_state(
        self,
        flow_summary: DocsFlowSummary,
        record: FlowExecutionRecord,
        now: datetime.datetime,
    ) -> DocsFlowExecutionState:
        """Reduce what the backend holds on a flow to what the page shows."""
        latest = record.latest
        if latest is None:
            return DocsFlowExecutionState(
                flow_id=flow_summary.node_id,
                reached=True,
                message=NO_EXECUTION_MESSAGE,
            )

        runs = [
            self._build_run(
                info=info,
                record=record,
                now=now,
                is_latest=index == 0,
            )
            for index, info in enumerate(record.history)
        ]
        period_seconds = datetime.timedelta(days=DEFAULT_HISTORY_DAYS).total_seconds()
        in_period = [
            run
            for run in runs
            if (age := _age_seconds(moment=run.started_at, now=now)) is not None
            and age <= period_seconds
        ]
        latest_run = (
            runs[0]
            if runs
            else self._build_run(
                info=latest,
                record=record,
                now=now,
                is_latest=True,
            )
        )
        # The watermarks describe the data the flow has delivered, so they come
        # from the state a failed attempt leaves untouched.
        last_success = record.last_success
        delivered = last_success or latest
        return DocsFlowExecutionState(
            flow_id=flow_summary.node_id,
            reached=True,
            flow_uid=latest.flow_uid,
            execution_status=latest.execution_status,
            outcome=latest_run.outcome,
            started_at=latest.started_at,
            ended_at=latest.ended_at,
            duration_seconds=latest_run.duration_seconds,
            execution_error=latest_run.error,
            requestor=latest.requestor,
            data_load_strategy=latest.data_load_strategy,
            pull_from=latest.pull_from,
            pull_to=latest.pull_to,
            source_extracted_at=delivered.source_extracted_at,
            source_last_updated_at=delivered.source_last_updated_at,
            previous_layer_last_updated_at=delivered.previous_layer_last_updated_at,
            last_success_at=last_success.ended_at if last_success is not None else None,
            rows_read=latest_run.rows_read,
            rows_written=latest_run.rows_written,
            rows_in_error=latest_run.rows_in_error,
            steps=[
                step.model_dump(
                    mode="json",
                    exclude={"query", "flow_uid"},
                    exclude_none=True,
                )
                for step in latest.steps or []
            ],
            history=in_period,
            history_truncated=(
                len(record.history) >= self.runs_per_flow
                and len(in_period) == len(runs)
            ),
        )

    @staticmethod
    def _build_run(
        info: FlowExecutionInfo,
        record: FlowExecutionRecord,
        now: datetime.datetime,
        is_latest: bool,
    ) -> DocsFlowRun:
        """Summarise one execution with the counters of its steps."""
        metrics = record.metrics.get(info.flow_uid)
        return DocsFlowRun(
            flow_uid=info.flow_uid,
            outcome=classify_run_outcome(
                info=info,
                now=now,
                is_latest=is_latest,
            ),
            started_at=info.started_at,
            ended_at=info.ended_at,
            duration_seconds=_duration_seconds(info=info),
            data_load_strategy=info.data_load_strategy,
            rows_read=metrics.rows_read if metrics is not None else None,
            rows_written=metrics.rows_written if metrics is not None else None,
            rows_in_error=metrics.rows_in_error if metrics is not None else None,
            error=_shorten(text=info.execution_error),
            pull_from=info.pull_from,
            pull_to=info.pull_to,
            previous_layer_last_updated_at=info.previous_layer_last_updated_at,
            source_extracted_at=info.source_extracted_at,
            period_key=info.period_key,
            scheduled_at=info.scheduled_at,
        )

    def _build_sla(
        self,
        executions: list[DocsFlowExecutionState],
        now: datetime.datetime,
    ) -> list[DocsFlowSlaState]:
        """Compare each flow's declared cadence with its last successful run."""
        execution_by_flow = {execution.flow_id: execution for execution in executions}
        sla_states: list[DocsFlowSlaState] = []

        for flow_summary in self.snapshot.flows:
            for schedule in flow_summary.schedules or []:
                if self.environment is not None and (
                    schedule.environment != self.environment
                ):
                    continue
                frequency_value = (
                    str(schedule.frequency.get("value"))
                    if schedule.frequency is not None
                    else None
                )
                expected = expected_interval_seconds(frequency_value=frequency_value)
                execution = execution_by_flow.get(flow_summary.node_id)
                last_status = (
                    execution.execution_status if execution is not None else None
                )
                last_success = (
                    execution.last_success_at if execution is not None else None
                )
                age = _age_seconds(
                    moment=last_success,
                    now=now,
                )
                sla_states.append(
                    DocsFlowSlaState(
                        flow_id=flow_summary.node_id,
                        environment=schedule.environment,
                        frequency=frequency_value,
                        expected_interval_seconds=expected,
                        tolerance_ratio=SLA_TOLERANCE_RATIO,
                        last_success_at=last_success,
                        last_status=last_status,
                        age_seconds=age,
                        status=(
                            self._sla_status(
                                expected=expected,
                                age=age,
                                execution=execution,
                            )
                            if schedule.enabled
                            else SLA_STATUS_PAUSED
                        ),
                    )
                )

        return sla_states

    @staticmethod
    def _sla_status(
        expected: int | None,
        age: float | None,
        execution: DocsFlowExecutionState | None,
    ) -> str:
        """Classify a flow against its declared cadence.

        The latest record decides: a failed or still running latest attempt
        is reported as such rather than as "never run", and a backend that
        could not be read yields "unknown" instead of a verdict.
        """
        if execution is None or not execution.reached:
            return SLA_STATUS_UNKNOWN
        if execution.outcome is None:
            return SLA_STATUS_NEVER_RUN
        if execution.outcome in _SLA_STATUS_BY_OUTCOME:
            return _SLA_STATUS_BY_OUTCOME[execution.outcome]
        if age is None or expected is None:
            return SLA_STATUS_UNKNOWN
        if age <= expected * SLA_TOLERANCE_RATIO:
            return SLA_STATUS_ON_TIME
        return SLA_STATUS_LATE

    def _build_freshness(
        self,
        executions: list[DocsFlowExecutionState],
        now: datetime.datetime,
    ) -> list[DocsStructureFreshnessState]:
        """Derive each target structure's data age from its producing flow.

        Only a successful run delivers data, so without a timestamp on the
        data itself the last success dates it, never the latest attempt.
        """
        execution_by_flow = {execution.flow_id: execution for execution in executions}
        freshness: list[DocsStructureFreshnessState] = []

        for structure_summary in self.snapshot.structures:
            for producing_flow in structure_summary.produced_by:
                execution = execution_by_flow.get(producing_flow)
                if execution is None:
                    continue
                last_updated = (
                    execution.source_last_updated_at
                    or execution.previous_layer_last_updated_at
                    or execution.last_success_at
                )
                source = (
                    "source_last_updated_at"
                    if execution.source_last_updated_at is not None
                    else (
                        "previous_layer_last_updated_at"
                        if execution.previous_layer_last_updated_at is not None
                        else "last_success_at"
                    )
                )
                freshness.append(
                    DocsStructureFreshnessState(
                        structure_id=structure_summary.node_id,
                        last_updated_at=last_updated,
                        age_seconds=_age_seconds(
                            moment=last_updated,
                            now=now,
                        ),
                        source=source,
                        produced_by=producing_flow,
                    )
                )

        return freshness
