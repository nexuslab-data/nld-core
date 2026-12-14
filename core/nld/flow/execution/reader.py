import datetime
from typing import Any, cast

from pydantic import Field

from nld.connector.base.connector import SQLDataConnector
from nld.flow.execution.execution_info import (
    FlowExecutionInfo,
    FlowStepExecutionInfo,
)
from nld.flow.execution.manager import ExecutionBackendStateManager
from nld.flow.execution.table_columns import read_table_columns
from nld.flow.execution.utils import (
    EXECUTION_HISTORY_NAME,
    EXECUTION_STATE_NAME,
    EXECUTION_STEP_HISTORY_NAME,
)
from nld.flow.utils import FlowExecStatus
from nld.pydantic import NldBaseModel
from nld.utils import normalize_to_utc

# Every SQL execution backend prefixes its tables the same way.
EXECUTION_TABLE_PREFIX: str = "_nld"
EXECUTION_HISTORY_TABLE_NAME: str = f"{EXECUTION_TABLE_PREFIX}_{EXECUTION_HISTORY_NAME}"
EXECUTION_STATE_TABLE_NAME: str = f"{EXECUTION_TABLE_PREFIX}_{EXECUTION_STATE_NAME}"
EXECUTION_STEP_HISTORY_TABLE_NAME: str = (
    f"{EXECUTION_TABLE_PREFIX}_{EXECUTION_STEP_HISTORY_NAME}"
)

DEFAULT_RUNS_PER_FLOW: int = 30

EXECUTION_SUCCESS_STATUSES: frozenset[str] = frozenset(
    {
        FlowExecStatus.SUCCEEDED.value,
        FlowExecStatus.SUCCEEDED_WITH_WARNING.value,
    }
)

FlowKey = tuple[str, str]


class FlowExecutionMetrics(NldBaseModel):
    """What one execution read and wrote, summed over its steps.

    Field names are the step counters they add up. A counter no step of the
    execution reported stays ``None``: creating a view is not the same as
    writing zero rows.
    """

    flow_uid: str
    source_entries_in_success: int | None = None
    source_entries_in_error: int | None = None
    target_entries_inserted_in_success: int | None = None
    target_entries_inserted_in_error: int | None = None
    target_entries_updated_in_success: int | None = None
    target_entries_updated_in_error: int | None = None
    target_entries_logically_deleted_in_success: int | None = None
    target_entries_logically_deleted_in_error: int | None = None
    target_entries_deleted_in_success: int | None = None
    target_entries_deleted_in_error: int | None = None
    files_moved_in_success: int | None = None
    files_moved_in_error: int | None = None

    @classmethod
    def counter_names(cls) -> list[str]:
        """The step counters an execution is summarised by."""
        return [name for name in cls.model_fields if name != "flow_uid"]

    @classmethod
    def from_steps(
        cls,
        flow_uid: str,
        steps: list[FlowStepExecutionInfo],
    ) -> "FlowExecutionMetrics":
        """Sum the counters of steps that are already loaded."""
        return cls(
            flow_uid=flow_uid,
            **{
                name: _sum_reported([getattr(step, name) for step in steps])
                for name in cls.counter_names()
            },
        )

    @property
    def rows_read(self) -> int | None:
        """Rows or keys taken from the source."""
        return self.source_entries_in_success

    @property
    def rows_written(self) -> int | None:
        """Rows inserted, updated or deleted in the target."""
        return _sum_reported(
            [
                self.target_entries_inserted_in_success,
                self.target_entries_updated_in_success,
                self.target_entries_logically_deleted_in_success,
                self.target_entries_deleted_in_success,
            ]
        )

    @property
    def rows_in_error(self) -> int | None:
        """Rows the execution could not process, on either side."""
        return _sum_reported(
            [
                self.source_entries_in_error,
                self.target_entries_inserted_in_error,
                self.target_entries_updated_in_error,
                self.target_entries_logically_deleted_in_error,
                self.target_entries_deleted_in_error,
            ]
        )


class FlowExecutionRecord(NldBaseModel):
    """What a state backend holds about the executions of one flow.

    ``latest`` is the newest *attempt*, whatever its outcome, with its steps.
    ``last_success`` is the execution state the next incremental run resumes
    from: a failed run is written to the history but never advances it, so
    reading either one alone hides the other.
    """

    latest: FlowExecutionInfo | None = None
    last_success: FlowExecutionInfo | None = None
    history: list[FlowExecutionInfo] = Field(default_factory=list)
    metrics: dict[str, FlowExecutionMetrics] = Field(default_factory=dict)


class ExecutionBackendReader:
    """Reads the executions of every flow of a SQL backend, writing nothing.

    The execution state managers are built to run a flow: they create their
    tables when they are instantiated and read one flow at a time, the whole
    history of it. Neither suits a page that looks at a live environment, so
    this reader issues a fixed number of SELECT statements whatever the
    number of flows, and treats a table that does not exist as "nothing has
    run yet" instead of creating it.
    """

    # The executed SQL is by far the widest column, and no summary shows it.
    _EXCLUDED_STEP_FIELDS: frozenset[str] = frozenset({"query"})

    def __init__(
        self,
        connector: SQLDataConnector[Any],
        schema_name: str,
    ) -> None:
        self.connector = connector
        self.schema_name = schema_name
        self._model_manager = connector.get_model_manager()

    def read(
        self,
        runs_per_flow: int = DEFAULT_RUNS_PER_FLOW,
        started_since: datetime.datetime | None = None,
    ) -> dict[FlowKey, FlowExecutionRecord]:
        """Read the last ``runs_per_flow`` executions of every flow.

        With ``started_since``, the history and its counters keep only the
        runs started at or after that instant, plus the newest run of each
        flow whatever its age: a flow that has not run since then still
        shows its latest run, with its steps and its counters. Without it,
        the read does not change.
        """
        records: dict[FlowKey, FlowExecutionRecord] = {}

        history_columns = self._available_columns(
            table_name=EXECUTION_HISTORY_TABLE_NAME,
            model_class=FlowExecutionInfo,
        )
        if history_columns:
            for info in self._read_history(
                columns=history_columns,
                runs_per_flow=runs_per_flow,
                started_since=started_since,
            ):
                record = records.setdefault(
                    (info.flow_namespace, info.flow_name),
                    FlowExecutionRecord(),
                )
                record.history.append(info)

            steps_by_uid = self._read_latest_steps()
            metrics_by_uid = self._read_metrics(
                runs_per_flow=runs_per_flow,
                started_since=started_since,
            )
            for record in records.values():
                record.latest = record.history[0]
                record.latest.steps = steps_by_uid.get(record.latest.flow_uid, [])
                record.metrics = {
                    info.flow_uid: metrics_by_uid[info.flow_uid]
                    for info in record.history
                    if info.flow_uid in metrics_by_uid
                }

        for info in self._read_state():
            record = records.setdefault(
                (info.flow_namespace, info.flow_name),
                FlowExecutionRecord(),
            )
            if info.execution_status in EXECUTION_SUCCESS_STATUSES:
                record.last_success = info
            if record.latest is None:
                # The history can be purged while the state is kept.
                record.latest = info
        return records

    def _read_history(
        self,
        columns: list[str],
        runs_per_flow: int,
        started_since: datetime.datetime | None,
    ) -> list[FlowExecutionInfo]:
        """Read the newest executions of every flow, newest first."""
        kept_runs = self._kept_runs_condition(
            runs_per_flow=runs_per_flow,
            started_since=started_since,
        )
        return cast(
            "list[FlowExecutionInfo]",
            self._model_manager.read_models_from_query(
                model_class=FlowExecutionInfo,
                query=(
                    f"SELECT {', '.join(columns)} "
                    f"FROM ({self._ranked_history_query(columns=columns)}) ranked "
                    f"WHERE {kept_runs} "
                    "ORDER BY started_at DESC"
                ),
            ),
        )

    def _read_state(self) -> list[FlowExecutionInfo]:
        """Read the execution state of every flow, one row per flow."""
        columns = self._available_columns(
            table_name=EXECUTION_STATE_TABLE_NAME,
            model_class=FlowExecutionInfo,
        )
        if not columns:
            return []
        table = self._table(table_name=EXECUTION_STATE_TABLE_NAME)
        return cast(
            "list[FlowExecutionInfo]",
            self._model_manager.read_models_from_query(
                model_class=FlowExecutionInfo,
                query=f"SELECT {', '.join(columns)} FROM {table}",
            ),
        )

    def _read_latest_steps(self) -> dict[str, list[FlowStepExecutionInfo]]:
        """Read the steps of the newest execution of every flow."""
        columns = self._available_columns(
            table_name=EXECUTION_STEP_HISTORY_TABLE_NAME,
            model_class=FlowStepExecutionInfo,
            excluded=self._EXCLUDED_STEP_FIELDS,
        )
        if not columns:
            return {}
        selected = ", ".join(f"step.{column}" for column in columns)
        steps = cast(
            "list[FlowStepExecutionInfo]",
            self._model_manager.read_models_from_query(
                model_class=FlowStepExecutionInfo,
                query=(
                    f"SELECT {selected} "
                    f"{self._steps_of_ranked_runs(runs_per_flow=1)} "
                    "ORDER BY step.started_at"
                ),
            ),
        )
        steps_by_uid: dict[str, list[FlowStepExecutionInfo]] = {}
        for step in steps:
            steps_by_uid.setdefault(step.flow_uid, []).append(step)
        return steps_by_uid

    def _read_metrics(
        self,
        runs_per_flow: int,
        started_since: datetime.datetime | None,
    ) -> dict[str, FlowExecutionMetrics]:
        """Sum the step counters of every execution of the history read."""
        columns = self._available_columns(
            table_name=EXECUTION_STEP_HISTORY_TABLE_NAME,
            model_class=FlowExecutionMetrics,
        )
        counters = [column for column in columns if column != "flow_uid"]
        if not counters:
            return {}
        sums = ", ".join(f"SUM(step.{name}) AS {name}" for name in counters)
        ranked_steps = self._steps_of_ranked_runs(
            runs_per_flow=runs_per_flow,
            started_since=started_since,
        )
        metrics = cast(
            "list[FlowExecutionMetrics]",
            self._model_manager.read_models_from_query(
                model_class=FlowExecutionMetrics,
                query=(
                    f"SELECT step.flow_uid AS flow_uid, {sums} "
                    f"{ranked_steps} "
                    "GROUP BY step.flow_uid"
                ),
            ),
        )
        return {item.flow_uid: item for item in metrics}

    def _steps_of_ranked_runs(
        self,
        runs_per_flow: int,
        started_since: datetime.datetime | None = None,
    ) -> str:
        """The steps joined to the newest ``runs_per_flow`` runs of each flow."""
        steps = self._table(table_name=EXECUTION_STEP_HISTORY_TABLE_NAME)
        kept_runs = self._kept_runs_condition(
            runs_per_flow=runs_per_flow,
            started_since=started_since,
        )
        ranked_runs = self._ranked_history_query(columns=["flow_uid", "started_at"])
        return (
            f"FROM {steps} step "
            f"INNER JOIN ({ranked_runs}) ranked "
            "ON ranked.flow_uid = step.flow_uid "
            f"WHERE {kept_runs}"
        )

    def _kept_runs_condition(
        self,
        runs_per_flow: int,
        started_since: datetime.datetime | None,
    ) -> str:
        """The filter on the ranked runs that keeps those the read returns.

        The newest run of a flow is kept whatever its age, so that a flow
        that has not run since ``started_since`` still shows its latest run.
        The literal is the manager's own, prepared the way the column was
        written: there is no bound parameter on ``read_models_from_query``.
        """
        condition = f"ranked.run_rank <= {int(runs_per_flow)}"
        start = normalize_to_utc(started_since)
        if start is None:
            return condition
        literal = self._model_manager.render_sql_literal(start)
        return (
            f"{condition} AND (ranked.run_rank = 1 OR ranked.started_at >= {literal})"
        )

    def _ranked_history_query(
        self,
        columns: list[str],
    ) -> str:
        """The history with each execution's rank within its flow.

        The rank covers the whole history, not only the period read: the
        newest run of a flow must stay rank 1 whatever its age. The period
        bound is applied on top of the rank, by ``_kept_runs_condition``.
        """
        history = self._table(table_name=EXECUTION_HISTORY_TABLE_NAME)
        return (
            f"SELECT {', '.join(columns)}, "
            "ROW_NUMBER() OVER ("
            "PARTITION BY flow_namespace, flow_name ORDER BY started_at DESC"
            f") AS run_rank FROM {history} WHERE started_at IS NOT NULL"
        )

    def _table(
        self,
        table_name: str,
    ) -> str:
        """Render the reference of one backend table."""
        return self._model_manager.get_table_reference(
            schema_name=self.schema_name,
            table_name=table_name,
        )

    def _available_columns(
        self,
        table_name: str,
        model_class: type[NldBaseModel],
        excluded: frozenset[str] = frozenset(),
    ) -> list[str]:
        """The model fields the table really holds, none when it is missing.

        The environment being read may run another nld-core version than the
        reader: a column only one of them knows must cost that column, not
        the whole read.
        """
        existing = read_table_columns(
            self.connector,
            object_path=f"{self.schema_name}.{table_name}",
        )
        if existing is None:
            return []
        return [
            name
            for name in model_class.model_fields
            if name in existing and name not in excluded
        ]


def read_record_from_manager(
    manager: ExecutionBackendStateManager[Any],
    runs_per_flow: int = DEFAULT_RUNS_PER_FLOW,
) -> FlowExecutionRecord:
    """Read one flow from a backend that stores each flow in its own files.

    Those backends keep the state and the history of a flow in two files with
    the steps inline, so one read holds everything and there is nothing to
    group across flows.
    """
    state, full_history = manager.retrieve_latest_execution_state()
    history = sorted(
        (info for info in full_history.executions if info.started_at is not None),
        key=lambda info: info.started_at.timestamp() if info.started_at else 0.0,
        reverse=True,
    )[:runs_per_flow]
    last_success = state.last_processed
    if (
        last_success is not None
        and last_success.execution_status not in EXECUTION_SUCCESS_STATUSES
    ):
        last_success = None
    return FlowExecutionRecord(
        latest=history[0] if history else state.last_processed,
        last_success=last_success,
        history=history,
        metrics={
            info.flow_uid: FlowExecutionMetrics.from_steps(
                flow_uid=info.flow_uid,
                steps=info.steps or [],
            )
            for info in history
        },
    )


def _sum_reported(values: list[int | None]) -> int | None:
    """Sum the counters that were reported, None when none was."""
    reported = [value for value in values if value is not None]
    return sum(reported) if reported else None
