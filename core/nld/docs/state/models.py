from datetime import datetime
from typing import Any

from pydantic import Field as PydanticField

from nld.docs.models import DocsTaskNextRuns
from nld.pydantic import NldBaseModel

STATE_STATUS_OK: str = "ok"
STATE_STATUS_UNAVAILABLE: str = "unavailable"

SLA_STATUS_ON_TIME: str = "on_time"
SLA_STATUS_LATE: str = "late"
SLA_STATUS_FAILED: str = "failed"
SLA_STATUS_RUNNING: str = "running"
SLA_STATUS_INTERRUPTED: str = "interrupted"
SLA_STATUS_NEVER_RUN: str = "never_run"
SLA_STATUS_PAUSED: str = "paused"
SLA_STATUS_UNKNOWN: str = "unknown"

RUN_OUTCOME_SUCCEEDED: str = "succeeded"
RUN_OUTCOME_WARNING: str = "warning"
RUN_OUTCOME_FAILED: str = "failed"
RUN_OUTCOME_RUNNING: str = "running"
RUN_OUTCOME_INTERRUPTED: str = "interrupted"


class DocsStateSection(NldBaseModel):
    """Availability of one live-state section.

    Part A of the UI never depends on a database, so every state section
    carries its own availability and the reason it could not be read. The
    reason is a short category, never the driver's message: those routinely
    embed host names and user names, and the page may be served to others.
    """

    status: str = STATE_STATUS_UNAVAILABLE
    message: str | None = None


class DocsBackendState(NldBaseModel):
    """Where the metadata backend is and whether it answered."""

    section: DocsStateSection = PydanticField(default_factory=DocsStateSection)
    connection_name: str | None = None
    connector_type: str | None = None
    metadata_schema: str | None = None


class DocsStructureDeploymentState(NldBaseModel):
    """What the deployment backend holds for one structure."""

    structure_id: str
    namespace: str
    structure_name: str
    deployed_at: datetime | None = None
    deployment_id: str | None = None
    deployed_hash: str | None = None
    repository_hash: str | None = None
    drift: bool = False
    deployed: bool = False


class DocsFlowDeploymentState(NldBaseModel):
    """What the deployment backend holds for one flow."""

    flow_id: str
    namespace: str
    flow_name: str
    deployed_at: datetime | None = None
    deployment_id: str | None = None
    deployed_yaml_hash: str | None = None
    repository_yaml_hash: str | None = None
    drift: bool = False
    deployed: bool = False


class DocsFlowRun(NldBaseModel):
    """One recorded execution of a flow, reduced to what a history shows.

    ``outcome`` is what became of the run, which ``execution_status`` alone
    does not tell: a run writes its header without a status when it starts,
    so a pod killed half-way leaves the same record as a run in progress.

    The row counts add up the steps of the run and stay ``None`` when no step
    reported any, as for a view.

    The window it read (``pull_from`` to ``pull_to``) and the times it
    recorded for its source tell which runs upstream fed it: no run records
    its parent, so the lineage of an execution is inferred from them.

    ``period_key`` is the period the run served and ``scheduled_at`` the tick
    it was scheduled for, as the run recorded them; None when it recorded
    none.
    """

    flow_uid: str
    outcome: str
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_seconds: float | None = None
    data_load_strategy: str | None = None
    rows_read: int | None = None
    rows_written: int | None = None
    rows_in_error: int | None = None
    error: str | None = None
    pull_from: datetime | None = None
    pull_to: datetime | None = None
    previous_layer_last_updated_at: datetime | None = None
    source_extracted_at: datetime | None = None
    period_key: str | None = None
    scheduled_at: datetime | None = None


class DocsFlowExecutionState(NldBaseModel):
    """The executions recorded for one flow, newest attempt first.

    The top-level fields describe the latest *attempt*, whatever its outcome,
    while ``last_success_at`` comes from the execution state a failed run
    never advances: showing either one alone hides the other.

    ``reached`` tells whether the flow's state backend answered at all: a
    flow whose backend could not be read has no record but is not "never
    run", and the SLA classification keeps the two apart.

    ``history_truncated`` says the flow ran more often within the period
    than the number of runs read, so its counts over that period are a
    lower bound.
    """

    flow_id: str
    reached: bool = False
    flow_uid: str | None = None
    execution_status: str | None = None
    outcome: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_seconds: float | None = None
    execution_error: str | None = None
    requestor: str | None = None
    data_load_strategy: str | None = None
    pull_from: datetime | None = None
    pull_to: datetime | None = None
    source_extracted_at: datetime | None = None
    source_last_updated_at: datetime | None = None
    previous_layer_last_updated_at: datetime | None = None
    last_success_at: datetime | None = None
    rows_read: int | None = None
    rows_written: int | None = None
    rows_in_error: int | None = None
    steps: list[dict[str, Any]] = PydanticField(default_factory=list)
    history: list[DocsFlowRun] = PydanticField(default_factory=list)
    history_truncated: bool = False
    message: str | None = None


class DocsFlowSlaState(NldBaseModel):
    """The declared cadence of a flow compared with what actually ran.

    ``tolerance_ratio`` is the multiplier applied to the expected interval
    before a flow is called late, carried so the page can say which rule
    produced the badge.
    """

    flow_id: str
    environment: str | None = None
    frequency: str | None = None
    expected_interval_seconds: int | None = None
    tolerance_ratio: float | None = None
    last_success_at: datetime | None = None
    last_status: str | None = None
    age_seconds: float | None = None
    status: str = SLA_STATUS_UNKNOWN


class DocsStructureFreshnessState(NldBaseModel):
    """How old the data of one structure is, and where that age comes from."""

    structure_id: str
    last_updated_at: datetime | None = None
    age_seconds: float | None = None
    source: str | None = None
    produced_by: str | None = None


class DocsLiveState(NldBaseModel):
    """Everything the UI knows about the running system, at one instant.

    ``environment`` is the name the schedules are declared under and
    ``connection_profile`` what was actually connected to. They are two
    fields because a project may declare an environment without tying it to
    a profile, and the page must then not pass one database off as another.

    ``next_runs`` are the runs each scheduled task is expected to make after
    ``collected_at``, planned from the snapshot: fresher than those of the
    build, and there even when no backend answers.
    """

    collected_at: datetime
    environment: str | None = None
    connection_profile: str | None = None
    history_days: int | None = None
    available: bool = False
    message: str | None = None
    backend: DocsBackendState = PydanticField(default_factory=DocsBackendState)
    structure_deployments: list[DocsStructureDeploymentState] = PydanticField(
        default_factory=list
    )
    flow_deployments: list[DocsFlowDeploymentState] = PydanticField(
        default_factory=list
    )
    executions: list[DocsFlowExecutionState] = PydanticField(default_factory=list)
    sla: list[DocsFlowSlaState] = PydanticField(default_factory=list)
    freshness: list[DocsStructureFreshnessState] = PydanticField(default_factory=list)
    deployment_section: DocsStateSection = PydanticField(
        default_factory=DocsStateSection
    )
    execution_section: DocsStateSection = PydanticField(
        default_factory=DocsStateSection
    )
    next_runs: list[DocsTaskNextRuns] = PydanticField(default_factory=list)
