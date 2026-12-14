from typing import Any

import click

from nld.cli import params, requires_wrapper
from nld.cli.flow.requires_flow import manage_flow_cli_exception
from nld.flow.deploy.flow_change_set import FlowChangeSet
from nld.flow.task import (
    DataFlowDependencyGraphTask,
    DataFlowExecutionTask,
    DataFlowInfoTask,
    DataFlowListTask,
    DataFlowValidateTask,
    FlowStateIncrementalComputeTask,
)
from nld.flow.task.data_flow_deploy_task import FlowDeployTask
from nld.logging import StandardNldFormatter
from nld.scheduling import NldExecutionPeriodError, split_period_range
from nld.task.task_utils import execute_task

from . import params_flow
from .state_flow import state as state_group

# The options a --period range refuses, with the parameter each one sets.
_PERIOD_RANGE_CONFLICTING_OPTIONS: tuple[tuple[str, str], ...] = (
    ("--full", "full"),
    ("--periods", "periods"),
    ("--period-from", "period_from"),
    ("--period-to", "period_to"),
)


@click.group(name="flow", no_args_is_help=True)
@click.pass_context
def flow(ctx: click.Context, /, **kwargs: Any) -> None:
    """Flow commands"""


flow.add_command(state_group)


@requires_wrapper.nld_command(
    group=flow,
    command_name="info",
    logger_formatter=StandardNldFormatter(),
    with_project=True,
)
@params_flow.flow_name
@params_flow.flow_namespace
@params.nld_root_folder_path
def flow_info(ctx: Any, **kwargs: Any) -> tuple[bool, Any]:
    """Get data flow information."""
    return execute_task(DataFlowInfoTask)  # type: ignore[no-any-return]


@requires_wrapper.nld_command(
    group=flow,
    command_name="list",
    logger_formatter=StandardNldFormatter(),
    silent_completion=True,
    with_project=True,
)
@params_flow.flow_namespace
@params_flow.list_incremental_type
@params.nld_root_folder_path
def flow_list(ctx: Any, **kwargs: Any) -> tuple[bool, Any]:
    """List data flows, optionally filtered by --incremental-type."""
    return execute_task(DataFlowListTask)  # type: ignore[no-any-return]


@requires_wrapper.nld_command(
    group=flow,
    command_name="deps",
    logger_formatter=StandardNldFormatter(),
    with_project=True,
)
@params.nld_root_folder_path
@params_flow.output_format
@params_flow.deps_flow_name
@params_flow.deps_structure_name
@params_flow.deps_namespace
@params_flow.deps_downstream
@params_flow.deps_upstream
@params_flow.deps_override_output_folder_path
def flow_deps(ctx: Any, **kwargs: Any) -> tuple[bool, Any]:
    """Output the flow dependency graph."""
    return execute_task(DataFlowDependencyGraphTask)  # type: ignore[no-any-return]


@requires_wrapper.nld_command(
    group=flow,
    command_name="validate",
    logger_formatter=StandardNldFormatter(),
    silent_completion=True,
    with_project=True,
)
@params.nld_root_folder_path
def flow_validate(ctx: Any, **kwargs: Any) -> Any:
    """Check that every flow and structure model reference resolves.

    Each flow target structure and predecessor, and both sides of every
    structure model link, must name a structure the project declares,
    fully qualified or relative to the namespace declaring the reference.
    The check reads the repository only and exits 1 on a dangling
    reference, so CI can gate on it.
    """
    result = execute_task(DataFlowValidateTask)
    if result is False:
        # A non-zero exit is what lets CI gate on a dangling reference
        # without parsing output.
        ctx.exit(1)
    return result


@requires_wrapper.nld_command(
    group=flow,
    command_name="execute",
    completion_label="Flow execution",
    logger_formatter=StandardNldFormatter(),
    ignore_unknown_options=True,
    allow_extra_args=True,
    with_project=True,
    manage_cli_exception=manage_flow_cli_exception,
)
@params.nld_root_folder_path
@params_flow.flow_name_optional
@params_flow.flow_namespace
@params.profile_name
@params_flow.deps_downstream
@params_flow.deps_upstream
@params_flow.full
@params_flow.render
@params_flow.with_delta
@params_flow.with_views
@params_flow.state_compute_only
@params_flow.planned_state_policy
@params_flow.execution_period
def flow_execute(
    ctx: click.Context,
    **kwargs: Any,
) -> Any:
    """Execute a data flow by name, or all flows in a namespace.

    When neither --name nor --namespace is given, every flow in the
    project is executed in dependency order.

    With --state-compute-only, the flow is not executed; instead the
    incremental processing state is computed and persisted, exactly like
    'nld flow state incremental compute --persist'.

    --profile-name selects a single credential profile applied to every
    connection the flow opens, including the state backend. It overrides
    any per-connection profile pinned in the flow definition; when it is
    omitted, each connection falls back to its definition profile and then
    to its default profile.

    --period runs the flow for a period of its scheduling instead of the
    one determined from the clock and its predecessors, and
    <from>..<to> runs a by_target_period flow once per period of the range.
    """
    from nld.task.context import NldExecutionContext

    nld_execution_context = NldExecutionContext.require_current()
    task_params = nld_execution_context.task_request.get_parameters()

    name = task_params.get("name")

    execution_period: str | None = task_params.get("execution_period")
    if execution_period is not None:
        _check_execution_period_usage(
            task_params=task_params,
            execution_period=execution_period,
        )

    if task_params.get("state_compute_only"):
        # State compute is a single-flow operation backed by the same
        # task as 'nld flow state incremental compute', so lineage
        # fan-out has no meaning here.
        if name is None:
            raise click.UsageError("--state-compute-only requires --name.")
        if task_params.get("downstream") or task_params.get("upstream"):
            raise click.UsageError(
                "--state-compute-only is incompatible with --downstream / --upstream.",
            )
        return execute_task(
            FlowStateIncrementalComputeTask,
            extra_init_params={
                "persist": True,
                # State compute never mutates target data, so the source
                # request is always auto-confirmed without prompting.
                "confirm_source_request": lambda message: True,
            },
        )

    return execute_task(DataFlowExecutionTask)


def _check_execution_period_usage(
    task_params: dict[str, Any],
    execution_period: str,
) -> None:
    """Refuse the options a ``--period`` run cannot combine with.

    A single period combines with --full, --periods, --period-from and
    --period-to and is only recorded; a range defines the runs, so it
    refuses them.

    Raises:
        click.UsageError: If an option conflicts with ``--period``.
    """
    if task_params.get("name") is None:
        raise click.UsageError("--period requires --name.")
    if task_params.get("downstream") or task_params.get("upstream"):
        raise click.UsageError(
            "--period is incompatible with --downstream / --upstream.",
        )
    if task_params.get("state_compute_only"):
        raise click.UsageError("--period is incompatible with --state-compute-only.")
    try:
        period_range = split_period_range(execution_period)
    except NldExecutionPeriodError as error:
        raise click.UsageError(error.message) from error
    if period_range is None:
        return
    conflicting_options = [
        option
        for option, parameter_name in _PERIOD_RANGE_CONFLICTING_OPTIONS
        if task_params.get(parameter_name)
    ]
    if conflicting_options:
        raise click.UsageError(
            f"A --period range defines the runs: it is incompatible with "
            f"{', '.join(conflicting_options)}.",
        )


@requires_wrapper.nld_command(
    group=flow,
    command_name="deploy",
    logger_formatter=StandardNldFormatter(),
    with_project=True,
)
@params.nld_root_folder_path
@params_flow.flow_name_optional
@params_flow.deploy_namespace
@params_flow.deploy_downstream
@params_flow.deploy_upstream
@params_flow.deploy_interactive
@params_flow.deploy_preview
@params_flow.deploy_output
@params_flow.deploy_adopt
@params_flow.deploy_allow_drift
@params_flow.deploy_rebuild
def flow_deploy(ctx: Any, **kwargs: Any) -> Any:
    """Deploy the committed flow & structure definitions to the target.

    The change set is always computed in memory against the live
    target and applied immediately: deployment changes shape and
    records state, it never executes flows. Pass --preview to print
    the computed change set (including the structure DDL) without
    applying anything — the command then exits with code 2 when
    changes are pending (0 when in sync) and --output writes the
    change set as JSON. --no-interactive skips the confirmation
    prompt, for CI pipelines.

    A target modified outside nld refuses the deploy by default;
    --adopt records the live schema as a flagged baseline first,
    --allow-drift deploys against it anyway, and --rebuild
    recreates the in-scope structures from the assets.

    --namespace deploys one namespace on its own schema: only its
    flows, structures and change-file directives, under a lock on
    its targets, so namespaces on distinct schemas deploy in
    parallel.
    """
    result = execute_task(FlowDeployTask)
    if (
        kwargs.get("preview")
        and isinstance(result, FlowChangeSet)
        and not result.is_empty()
    ):
        # Distinct exit code so CI drift gates can branch on
        # "changes pending" without parsing output.
        ctx.exit(2)
    return result
