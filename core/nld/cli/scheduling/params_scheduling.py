import click

from nld.cli import params
from nld.scheduling import ExecutionFrequency

environment = click.option(
    "--env",
    "environment",
    required=False,
    default=None,
    help=(
        "Environment to resolve scheduling for. Falls back to the "
        "NLD__ENVIRONMENT variable, then environments.default."
    ),
)

catalog_folder = click.option(
    "--catalog",
    "catalog",
    type=str,
    default=None,
    required=False,
    help=(
        "Folder holding nld_project_catalog.yml: external predecessors are then "
        "checked against the flows of the other products (not checked without it)."
    ),
)

output_format = click.option(
    "--format",
    "output_format",
    type=click.Choice(
        ["json", "mermaid"],
        case_sensitive=False,
    ),
    default="json",
    help="Output format for the scheduling dependency graph.",
)

deps_task_name = click.option(
    "--task-name",
    "task_name",
    required=False,
    default=None,
    help="Name of the scheduled task to filter lineage on.",
)

deps_namespace = click.option(
    "--namespace",
    "namespace",
    required=False,
    default=None,
    help="Namespace of the task to filter lineage on.",
)

deps_downstream = click.option(
    "--downstream",
    is_flag=True,
    default=False,
    help="Show only downstream lineage from the specified task.",
)

deps_upstream = click.option(
    "--upstream",
    is_flag=True,
    default=False,
    help="Show only upstream lineage from the specified task.",
)

deps_override_output_folder_path = params.override_output_folder_path(
    "The file is named `scheduling_dependency_graph.json` "
    "(or `.mmd` with `--format mermaid`).",
)

frequency_filter = click.option(
    "--frequency",
    "frequency",
    required=False,
    default=None,
    type=click.Choice(
        sorted(str(value) for value in ExecutionFrequency),
        case_sensitive=False,
    ),
    help="Only report the flows declaring this intended execution frequency.",
)

task_name = click.option(
    "--name",
    required=True,
    help="Name of the scheduled flow task",
)

task_namespace = click.option(
    "--namespace",
    required=False,
    default=None,
    help="Namespace of the scheduled flow task",
)

next_task_name = click.option(
    "--name",
    "name",
    required=False,
    default=None,
    help=(
        "Name of the scheduled flow task to show the next ticks of. "
        "Every schedule-triggered task when omitted."
    ),
)

next_count = click.option(
    "--count",
    "count",
    type=click.IntRange(min=1),
    default=5,
    show_default=True,
    help="Number of next ticks to show per task.",
)

plan_from = click.option(
    "--from",
    "from_date",
    required=True,
    help=(
        "First day of the range (YYYY-MM-DD), in the environment's scheduling timezone."
    ),
)

plan_to = click.option(
    "--to",
    "to_date",
    required=True,
    help="Last day of the range (YYYY-MM-DD), included.",
)

plan_task_name = click.option(
    "--name",
    "name",
    required=False,
    default=None,
    help=(
        "Name of the scheduled flow task to plan. Every scheduled task when omitted."
    ),
)

plan_display_format = click.option(
    "--format",
    "display_format",
    type=click.Choice(
        ["table", "json"],
        case_sensitive=False,
    ),
    default="table",
    show_default=True,
    help=(
        "'table' prints an aligned table; 'json' prints the expected runs as JSON "
        "on stdout."
    ),
)
