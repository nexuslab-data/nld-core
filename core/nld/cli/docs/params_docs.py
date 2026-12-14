import click

target_folder = click.option(
    "--target",
    type=str,
    help="Folder the documentation site is written to",
    default=None,
    required=False,
)

environment = click.option(
    "--env",
    "environment",
    type=str,
    help="Environment the live state is read for",
    default=None,
    required=False,
)

host = click.option(
    "--host",
    type=str,
    help="Address the local server binds to (default: 127.0.0.1)",
    default="127.0.0.1",
    required=False,
)

port = click.option(
    "--port",
    type=int,
    help="Port the local server listens on (default: 8765)",
    default=8765,
    required=False,
)

no_state = click.option(
    "--no-state",
    "no_state",
    is_flag=True,
    default=False,
    help="Serve the project documentation only, without the live-state API",
)

no_build = click.option(
    "--no-build",
    "no_build",
    is_flag=True,
    default=False,
    help="Serve an already generated site instead of regenerating it",
)

open_browser = click.option(
    "--open",
    "open_browser",
    is_flag=True,
    default=False,
    help="Open the served site in the default browser",
)

sync_interval = click.option(
    "--sync-interval",
    "sync_interval",
    type=click.IntRange(min=0, max=7 * 24 * 60),
    help="Sync the live state into the store every this many minutes, 0 to "
    "switch the automatic sync off; replaces the schedule set on the Admin page "
    "(default: that schedule, off until switched on)",
    default=None,
    required=False,
)

state_store = click.option(
    "--state-store",
    "state_store",
    type=str,
    help="DuckDB file the synced live state is kept in, or 'memory' "
    "(default: output/nld-docs-state/<env>[-<profile>].duckdb under the project)",
    default=None,
    required=False,
)

min_coverage = click.option(
    "--min-coverage",
    "min_coverage",
    type=float,
    help="Fail when the documented share of assets is under this ratio (0.0-1.0)",
    default=None,
    required=False,
)

base_url = click.option(
    "--base-url",
    "base_url",
    type=str,
    help="Public URL the site is served from, when it is not the folder root",
    default=None,
    required=False,
)

state_url = click.option(
    "--state-url",
    "state_url",
    type=str,
    help="Where the page reads its live state from (an API or a state.json)",
    default=None,
    required=False,
)

catalog_folder = click.option(
    "--catalog",
    type=str,
    help="Folder holding nld_project_catalog.yml (default: the root folder)",
    default=None,
    required=False,
)

state_source = click.option(
    "--state-source",
    "state_source",
    type=click.Choice(["none", "file", "api"], case_sensitive=False),
    help="How the published page reaches its live state (default: file when "
    "--state-url is given, otherwise none)",
    default=None,
    required=False,
)

profile_name = click.option(
    "--profile-name",
    "profile_name",
    type=str,
    help="Connection profile the live state is read through "
    "(default: the one the environment declares)",
    default=None,
    required=False,
)

history_runs = click.option(
    "--history-runs",
    "history_runs",
    type=click.IntRange(min=1),
    help="Executions read per flow, newest first (default: 1000)",
    default=None,
    required=False,
)

with_state = click.option(
    "--with-state",
    "with_state",
    is_flag=True,
    default=False,
    help="Collect every project's live state and publish it with the sites",
)
