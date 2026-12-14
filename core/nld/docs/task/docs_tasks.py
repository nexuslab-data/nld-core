import os
import re
import webbrowser
from typing import Any, ClassVar

from nld.docs.catalog import (
    CatalogProjectBuild,
    CatalogProjectFailure,
    CatalogSiteBuilder,
    collect_catalog_structure_owners,
)
from nld.docs.models import (
    ISSUE_KIND_SCHEDULING,
    ISSUE_KIND_UNUSED_TEMPLATE,
    STATE_SOURCE_API,
    STATE_SOURCE_FILE,
    STATE_SOURCE_NONE,
    DocsSiteConfig,
    ProjectSnapshot,
)
from nld.docs.server.docs_server import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    DocsServedSite,
    DocsServer,
    is_loopback_host,
)
from nld.docs.site.site_builder import DocsSiteBuilder
from nld.docs.snapshot_builder import ProjectSnapshotBuilder
from nld.docs.state.collector import LiveStateCollector
from nld.docs.state.store import (
    MAX_SYNC_INTERVAL_MINUTES,
    SYNC_STATUS_SUCCEEDED,
    DocsStateStore,
    DocsStateStoreLockedError,
    DocsSyncRun,
    DocsSyncSchedule,
    MemoryStateStore,
    open_state_store,
)
from nld.docs.state.sync import (
    DocsStateSynchronizer,
    StateCollect,
)
from nld.docs.state.target import DocsStateTarget
from nld.parameters import ExecutionParameterDefinition
from nld.project.project_catalog import NldProjectCatalog
from nld.task.base import StandardTask

DEFAULT_TARGET_FOLDER_NAME: str = os.path.join("output", "nld-docs")

# Beside the site, never inside it: the site folder is served as is, and the
# store holds what the backends returned.
DEFAULT_STATE_STORE_FOLDER_NAME: str = os.path.join("output", "nld-docs-state")

# The level each issue kind is logged at, ``error`` for the others.
_ISSUE_LEVELS: dict[str, str] = {
    ISSUE_KIND_SCHEDULING: "warning",
    ISSUE_KIND_UNUSED_TEMPLATE: "info",
}

# What the commands reading the live state take besides the environment.
STATE_INIT_PARAMS: list[str | ExecutionParameterDefinition] = [
    ExecutionParameterDefinition(name="profile_name", mandatory=False),
    ExecutionParameterDefinition(name="history_runs", mandatory=False, data_type="int"),
]

SERVER_INIT_PARAMS: list[str | ExecutionParameterDefinition] = [
    ExecutionParameterDefinition(name="host", mandatory=False),
    ExecutionParameterDefinition(name="port", mandatory=False, data_type="int"),
    ExecutionParameterDefinition(name="no_state", mandatory=False, data_type="bool"),
    ExecutionParameterDefinition(
        name="open_browser", mandatory=False, data_type="bool"
    ),
    ExecutionParameterDefinition(
        name="sync_interval", mandatory=False, data_type="int"
    ),
    ExecutionParameterDefinition(name="state_store", mandatory=False),
]


def default_state_store_path(
    root_folder_path: str,
    environment: str | None,
    profile_name: str | None,
    prefix: str = "",
) -> str:
    """One store file per environment and profile, so their states never mix."""
    label = "-".join(part for part in (environment or "default", profile_name) if part)
    safe_label = re.sub(r"[^A-Za-z0-9_.-]+", "_", label)
    return os.path.join(
        root_folder_path,
        DEFAULT_STATE_STORE_FOLDER_NAME,
        f"{prefix}{safe_label}.duckdb",
    )


def resolve_sync_schedule(sync_interval: int | None) -> DocsSyncSchedule | None:
    """The schedule ``--sync-interval`` sets; None keeps the one the store holds.

    0 switches the automatic sync off, any other value syncs every that many
    minutes.
    """
    if sync_interval is None:
        return None
    if not 0 <= sync_interval <= MAX_SYNC_INTERVAL_MINUTES:
        raise ValueError(
            f"--sync-interval takes minutes, from 0 to {MAX_SYNC_INTERVAL_MINUTES}: "
            f"{sync_interval}"
        )
    if sync_interval == 0:
        return DocsSyncSchedule(enabled=False)
    return DocsSyncSchedule(enabled=True, interval_minutes=sync_interval)


def describe_sync_schedule(schedule: DocsSyncSchedule | None) -> str:
    """Say in the terminal when the live state is synced."""
    if schedule is None or not schedule.enabled:
        return (
            "Live state synced on demand, from the Admin page, where an automatic "
            "sync can be switched on"
        )
    return (
        f"Live state synced every {schedule.interval_minutes:g} minute(s), "
        f"and on demand from the Admin page"
    )


def create_state_synchronizer(
    task: StandardTask,
    collectors: dict[str, StateCollect],
    state_store: str | None,
    default_store_path: str,
    sync_interval: int | None,
) -> DocsStateSynchronizer:
    """Open the store and build the synchroniser the server runs."""
    path = state_store or default_store_path
    store: DocsStateStore
    try:
        store = open_state_store(path=path)
    except DocsStateStoreLockedError as error:
        store = MemoryStateStore(fallback_reason=str(error))
    if store.fallback_reason:
        task.log_warn(store.fallback_reason)
    task.log_info(
        f"Live state kept in {store.location}"
        if store.location
        else "Live state kept in memory"
    )

    schedule = resolve_sync_schedule(sync_interval=sync_interval)
    task.log_info(describe_sync_schedule(schedule=schedule or store.load_schedule()))

    def report(sync_run: DocsSyncRun) -> None:
        """Say in the terminal how each sync went."""
        summary = (
            f"State of {sync_run.project} synced ({sync_run.trigger}) in "
            f"{sync_run.duration_seconds or 0:.1f} s: {sync_run.flows_read} "
            f"flow(s) read, {sync_run.runs_stored} run(s) stored"
        )
        if sync_run.status == SYNC_STATUS_SUCCEEDED:
            task.log_info(summary)
        else:
            task.log_warn(f"{summary}; failed: {sync_run.message}")

    return DocsStateSynchronizer(
        store=store,
        collectors=collectors,
        schedule=schedule,
        listener=report,
    )


def log_state_target(
    task: StandardTask,
    collector: LiveStateCollector,
) -> None:
    """Say which system the state comes from, and warn when none was chosen."""
    target = collector.target
    task.log_info(
        f"Live state read through connection profile '{target.profile_label}'"
        + (f" for environment '{target.environment}'" if target.environment else "")
    )
    if target.is_unbound:
        task.log_warn(
            f"Environment '{target.environment}' declares no connection_profile, "
            f"so the default one is read. Pass --profile-name, or declare "
            f"environments.values.{target.environment}.connection_profile in "
            f"nld_project.yml."
        )


class AbstractDocsTask(StandardTask):
    """Common wiring of the ``nld docs`` commands.

    Loads every entity type — the documentation covers the whole project, not
    a slice of it — and resolves the target folder the site is written to.
    """

    init_params: ClassVar[list[str | ExecutionParameterDefinition]] = [
        ExecutionParameterDefinition(name="target", mandatory=False),
        ExecutionParameterDefinition(name="environment", mandatory=False),
        ExecutionParameterDefinition(name="base_url", mandatory=False),
        ExecutionParameterDefinition(name="state_url", mandatory=False),
        ExecutionParameterDefinition(name="state_source", mandatory=False),
        ExecutionParameterDefinition(name="catalog", mandatory=False),
    ]
    run_params: ClassVar[list[str | ExecutionParameterDefinition]] = []

    def __init__(
        self,
        target: str | None = None,
        environment: str | None = None,
        base_url: str | None = None,
        state_url: str | None = None,
        state_source: str | None = None,
        catalog: str | None = None,
        profile_name: str | None = None,
        history_runs: int | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.environment = environment
        self.profile_name = profile_name
        self.history_runs = history_runs
        self.catalog_folder_path = os.path.abspath(catalog) if catalog else None
        self.base_url = base_url
        self.state_url = state_url
        self.state_source = state_source
        self.execution_context.load_entities()
        self.target_folder_path = self._resolve_target_folder_path(target=target)

    def _resolve_target_folder_path(
        self,
        target: str | None,
    ) -> str:
        """Resolve where the site is written, defaulting inside the project."""
        if target is not None:
            return os.path.abspath(target)
        return os.path.join(
            self.execution_context.get_nld_root_folder_path(),
            DEFAULT_TARGET_FOLDER_NAME,
        )

    def build_snapshot(self) -> ProjectSnapshot:
        """Build the project snapshot from the loaded entities.

        Naming a catalog lets a reference into another project of the
        platform be recognised as external rather than broken, which for
        a refined layer reading its acquisition layer is the difference
        between a clean report and a page of false alarms.
        """
        builder = ProjectSnapshotBuilder(
            execution_context=self.execution_context,
            environment=self.environment,
            external_structures=self.external_structures(),
        )
        return builder.build()

    def state_collector(
        self,
        snapshot: ProjectSnapshot,
    ) -> LiveStateCollector:
        """Build the collector of the environment the command names."""
        collector = LiveStateCollector.for_environment(
            execution_context=self.execution_context,
            snapshot=snapshot,
            environment=self.environment,
            profile_name=self.profile_name,
            runs_per_flow=self.history_runs,
        )
        log_state_target(task=self, collector=collector)
        return collector

    def external_structures(self) -> dict[str, str]:
        """Structures declared by the other projects of the catalog."""
        if self.catalog_folder_path is None:
            return {}
        return collect_catalog_structure_owners(
            catalog_folder_path=self.catalog_folder_path,
            environment=self.environment,
            exclude_root=self.execution_context.get_nld_root_folder_path(),
        )

    def site_config(
        self,
        snapshot: ProjectSnapshot,
        state_source: str,
    ) -> DocsSiteConfig:
        """Describe, for the generated page, where its data lives."""
        return DocsSiteConfig(
            base_url=self.base_url or ".",
            state_source=state_source,
            state_url=self.state_url,
            project_name=snapshot.project.name,
        )

    def resolve_state_source(
        self,
        default: str = STATE_SOURCE_NONE,
    ) -> str:
        """Resolve how the published page should reach its live state.

        An explicit ``--state-source`` wins; otherwise naming a state URL is
        taken as asking for it, which is the only reason to pass one.
        """
        if self.state_source:
            return self.state_source.lower()
        if self.state_url:
            return STATE_SOURCE_FILE
        return default

    def build_site(
        self,
        snapshot: ProjectSnapshot,
        with_launcher: bool = False,
        state_source: str = STATE_SOURCE_NONE,
    ) -> list[str]:
        """Write the site for a snapshot and log where it landed."""
        site_builder = DocsSiteBuilder(
            target_folder_path=self.target_folder_path,
        )
        written = site_builder.build(
            snapshot=snapshot,
            with_launcher=with_launcher,
            config=self.site_config(
                snapshot=snapshot,
                state_source=state_source,
            ),
        )
        self.log_info(f"Documentation site written to {self.target_folder_path}")
        return written

    def log_issues(
        self,
        snapshot: ProjectSnapshot,
    ) -> None:
        """Report the issues the build found, each with its level.

        An unused template is information and a scheduling finding a
        warning: neither fails ``nld docs check``. Every other issue is an
        error.
        """
        if not snapshot.issues:
            return
        self.log_info("Repository issues:")
        for issue in snapshot.issues:
            level = _ISSUE_LEVELS.get(issue.kind, "error")
            self.log_info(f"  [{level}] {issue.asset}: {issue.message}")


class DocsBuildTask(AbstractDocsTask):
    """``nld docs build`` — generate the static site from the project assets."""

    def run(self, **kwargs: Any) -> bool:
        """Build the snapshot and write the static site."""
        snapshot = self.build_snapshot()
        self.build_site(
            snapshot=snapshot,
            state_source=self.resolve_state_source(),
        )
        self._log_summary(snapshot=snapshot)
        self.log_issues(snapshot=snapshot)
        return True

    def _log_summary(
        self,
        snapshot: ProjectSnapshot,
    ) -> None:
        """Report what the snapshot holds."""
        coverage = snapshot.documentation_coverage
        self.log_info(
            f"{len(snapshot.structures)} structure(s), "
            f"{len(snapshot.flows)} flow(s), "
            f"{len(snapshot.namespaces)} namespace(s), "
            f"{len(snapshot.lineage.nodes)} lineage node(s)"
        )
        self.log_info(f"Documentation coverage: {coverage.documented}/{coverage.total}")


class DocsDeployTask(AbstractDocsTask):
    """``nld docs deploy`` — produce the self-contained deployable app."""

    def run(self, **kwargs: Any) -> bool:
        """Build the site together with its standalone launcher."""
        snapshot = self.build_snapshot()
        self.build_site(
            snapshot=snapshot,
            with_launcher=True,
            state_source=self.resolve_state_source(),
        )
        self.log_issues(snapshot=snapshot)
        self.log_info(
            f"Run it with: python {os.path.join(self.target_folder_path, 'serve.py')}"
        )
        return True


def serve_until_interrupted(
    task: StandardTask,
    server: DocsServer,
    exposes_state: bool,
    open_browser: bool,
) -> None:
    """Run a documentation server in the foreground, until Ctrl+C."""
    server.create()
    task.log_info(f"nld docs available on {server.url}")
    if exposes_state and not is_loopback_host(server.host):
        task.log_warn(
            f"Binding to {server.host} exposes the live-state API beyond this "
            f"machine; use --no-state or a loopback address on shared networks."
        )
    task.log_info("Press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        task.log_info("Stopped.")


class DocsServeTask(AbstractDocsTask):
    """``nld docs serve`` — build the site and serve it with the state API."""

    init_params: ClassVar[list[str | ExecutionParameterDefinition]] = [
        *AbstractDocsTask.init_params,
        *STATE_INIT_PARAMS,
        *SERVER_INIT_PARAMS,
        ExecutionParameterDefinition(
            name="no_build", mandatory=False, data_type="bool"
        ),
    ]

    def __init__(
        self,
        target: str | None = None,
        environment: str | None = None,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        no_state: bool = False,
        no_build: bool = False,
        open_browser: bool = False,
        sync_interval: int | None = None,
        state_store: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            target=target,
            environment=environment,
            **kwargs,
        )
        self.host = host
        self.port = port
        self.no_state = bool(no_state)
        self.no_build = bool(no_build)
        self.open_browser = bool(open_browser)
        self.sync_interval = sync_interval
        self.state_store = state_store

    def create_server(self) -> DocsServer:
        """Build the site when asked to and return the configured server."""
        snapshot = self.build_snapshot()
        if not self.no_build:
            self.build_site(
                snapshot=snapshot,
                state_source=(STATE_SOURCE_NONE if self.no_state else STATE_SOURCE_API),
            )

        synchronizer = None
        if not self.no_state:
            synchronizer = create_state_synchronizer(
                task=self,
                collectors={
                    snapshot.project.name: self.state_collector(
                        snapshot=snapshot
                    ).collect
                },
                state_store=self.state_store,
                default_store_path=default_state_store_path(
                    root_folder_path=self.execution_context.get_nld_root_folder_path(),
                    environment=self.environment,
                    profile_name=self.profile_name,
                ),
                sync_interval=self.sync_interval,
            )

        return DocsServer(
            site_folder_path=self.target_folder_path,
            snapshot=snapshot,
            synchronizer=synchronizer,
            host=self.host,
            port=self.port,
        )

    def run(self, **kwargs: Any) -> bool:
        """Serve the documentation until the process is interrupted."""
        serve_until_interrupted(
            task=self,
            server=self.create_server(),
            exposes_state=not self.no_state,
            open_browser=self.open_browser,
        )
        return True


class DocsStateBuildTask(AbstractDocsTask):
    """``nld docs state build`` — collect the live state into a file.

    A published site has no API to call. This task collects the state once
    and writes it beside the site, so a scheduled job can refresh it while
    the site itself stays static: no endpoint to expose, no credentials in
    a browser, no CORS. The cost is that the state is as fresh as the job.
    """

    init_params: ClassVar[list[str | ExecutionParameterDefinition]] = [
        *AbstractDocsTask.init_params,
        *STATE_INIT_PARAMS,
    ]

    def run(self, **kwargs: Any) -> bool:
        """Collect the live state and write it next to the site."""
        snapshot = self.build_snapshot()
        state = self.state_collector(snapshot=snapshot).collect()

        site_builder = DocsSiteBuilder(
            target_folder_path=self.target_folder_path,
        )
        path = site_builder.write_state(state=state)
        config = self.site_config(
            snapshot=snapshot,
            state_source=STATE_SOURCE_FILE,
        )
        config.state_generated_at = state.collected_at
        site_builder.write_config(config=config)

        self.log_info(f"Live state written to {path}")
        if not state.available:
            self.log_warn(
                "No backend could be reached; the published state will show "
                "every section as unavailable."
            )
        return True


class DocsCatalogBuildTask(StandardTask):
    """``nld docs catalog build`` — one site per catalogued project.

    A data platform is several nld projects, and a reader should not have to
    know which one holds the table they are after. Each project keeps its
    own self-contained site, so it can still be built and read alone, and a
    generated index ties them together with the dependency order the
    catalog already declares.

    ``--with-state`` also collects every project's live state, which turns
    that index into the cockpit of the platform.
    """

    init_params: ClassVar[list[str | ExecutionParameterDefinition]] = [
        ExecutionParameterDefinition(name="catalog", mandatory=False),
        ExecutionParameterDefinition(name="target", mandatory=False),
        ExecutionParameterDefinition(name="environment", mandatory=False),
        ExecutionParameterDefinition(name="base_url", mandatory=False),
        ExecutionParameterDefinition(
            name="with_state", mandatory=False, data_type="bool"
        ),
        *STATE_INIT_PARAMS,
    ]
    run_params: ClassVar[list[str | ExecutionParameterDefinition]] = []

    def __init__(
        self,
        catalog: str | None = None,
        target: str | None = None,
        environment: str | None = None,
        base_url: str | None = None,
        with_state: bool = False,
        profile_name: str | None = None,
        history_runs: int | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.catalog_folder_path = os.path.abspath(
            catalog or self.execution_context.get_nld_root_folder_path()
        )
        self.environment = environment
        self.base_url = base_url
        self.with_state = bool(with_state)
        self.profile_name = profile_name
        self.history_runs = history_runs
        self.target_folder_path = (
            os.path.abspath(target)
            if target is not None
            else os.path.join(
                self.execution_context.get_nld_root_folder_path(),
                DEFAULT_TARGET_FOLDER_NAME,
            )
        )

    def build_platform(
        self,
        state_source: str,
    ) -> tuple[CatalogSiteBuilder, list[CatalogProjectBuild]]:
        """Build every catalogued project and report what was built."""
        builder = CatalogSiteBuilder(
            catalog=NldProjectCatalog.from_yaml(root_path=self.catalog_folder_path),
            catalog_folder_path=self.catalog_folder_path,
            target_folder_path=self.target_folder_path,
            environment=self.environment,
            base_url=self.base_url,
            state_source=state_source,
            profile_name=self.profile_name,
            runs_per_flow=self.history_runs,
        )
        builds = builder.build()

        self.log_info(f"Platform documentation written to {self.target_folder_path}")
        self.log_separator_line()
        for build in builds:
            self.log_info(
                f"  {build.name}: {build.structures} structure(s), "
                f"{build.flows} flow(s) -> {build.folder}/"
            )
        self.log_separator_line()
        self.log_info(f"({len(builds)} project(s))")

        self._log_failures(
            title="project(s) could not be documented",
            failures=builder.failures,
        )
        self._log_failures(
            title="project(s) have no live state",
            failures=builder.state_failures,
        )
        self._log_state_targets(builder=builder)
        return builder, builds

    def _log_failures(
        self,
        title: str,
        failures: list[CatalogProjectFailure],
    ) -> None:
        """List the projects something could not be done for, with the reason."""
        if not failures:
            return
        self.log_warn(f"{len(failures)} {title}:")
        for failure in failures:
            self.log_warn(f"  {failure.name}: {failure.error}")

    def _log_state_targets(
        self,
        builder: CatalogSiteBuilder,
    ) -> None:
        """Report each distinct target once, not once per project."""
        reported: list[DocsStateTarget] = []
        for collector in builder.collectors.values():
            if collector.target not in reported:
                reported.append(collector.target)
                log_state_target(task=self, collector=collector)

    def run(self, **kwargs: Any) -> bool:
        """Build every catalogued project and the index linking them."""
        self.build_platform(
            state_source=STATE_SOURCE_FILE if self.with_state else STATE_SOURCE_NONE,
        )
        return True


class DocsCatalogServeTask(DocsCatalogBuildTask):
    """``nld docs catalog serve`` — the whole platform, with its live state.

    The projects are loaded once, at start-up; one synchroniser then reads
    their backends in turn, on the schedule and when the Admin page asks,
    and every page reads what it stored.
    """

    init_params: ClassVar[list[str | ExecutionParameterDefinition]] = [
        *DocsCatalogBuildTask.init_params,
        *SERVER_INIT_PARAMS,
    ]

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        no_state: bool = False,
        open_browser: bool = False,
        sync_interval: int | None = None,
        state_store: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.host = host
        self.port = port
        self.no_state = bool(no_state)
        self.open_browser = bool(open_browser)
        self.sync_interval = sync_interval
        self.state_store = state_store

    def create_server(self) -> DocsServer:
        """Build the platform and return the server of all its projects."""
        builder, builds = self.build_platform(
            state_source=STATE_SOURCE_NONE if self.no_state else STATE_SOURCE_API,
        )
        collectors: dict[str, StateCollect] = {
            build.name: builder.collectors[build.name].collect
            for build in builds
            if build.name in builder.collectors
        }
        synchronizer = (
            create_state_synchronizer(
                task=self,
                collectors=collectors,
                state_store=self.state_store,
                default_store_path=default_state_store_path(
                    root_folder_path=self.execution_context.get_nld_root_folder_path(),
                    environment=self.environment,
                    profile_name=self.profile_name,
                    prefix="catalog-",
                ),
                sync_interval=self.sync_interval,
            )
            if collectors
            else None
        )
        project_sites: dict[str, DocsServedSite] = {
            build.folder: DocsServedSite(
                snapshot=builder.snapshots[build.name],
                synchronizer=synchronizer if build.name in collectors else None,
                state_key=build.name,
            )
            for build in builds
        }
        return DocsServer(
            site_folder_path=self.target_folder_path,
            project_sites=project_sites,
            synchronizer=synchronizer,
            host=self.host,
            port=self.port,
        )

    def run(self, **kwargs: Any) -> bool:
        """Serve the platform until the process is interrupted."""
        serve_until_interrupted(
            task=self,
            server=self.create_server(),
            exposes_state=not self.no_state,
            open_browser=self.open_browser,
        )
        return True


class DocsCheckTask(AbstractDocsTask):
    """``nld docs check`` — gate on documentation coverage and broken references.

    Returns ``False`` when a cross-reference points at nothing, and when the
    documented share is under ``--min-coverage``, so CI can fail on either.
    """

    init_params: ClassVar[list[str | ExecutionParameterDefinition]] = [
        *AbstractDocsTask.init_params,
        ExecutionParameterDefinition(
            name="min_coverage", mandatory=False, data_type="float"
        ),
    ]

    def __init__(
        self,
        target: str | None = None,
        environment: str | None = None,
        min_coverage: float | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            target=target,
            environment=environment,
            **kwargs,
        )
        self.min_coverage = float(min_coverage) if min_coverage is not None else None

    def run(self, **kwargs: Any) -> bool:
        """Report undocumented assets and repository issues, and gate on them."""
        snapshot = self.build_snapshot()
        coverage = snapshot.documentation_coverage

        self.log_info("Documentation coverage:")
        self.log_separator_line()
        self.log_info(
            f"  {coverage.documented} of {coverage.total} documentable asset(s) "
            f"documented ({coverage.ratio:.0%})"
        )
        if coverage.missing:
            self.log_info("  Undocumented assets:")
            for asset in coverage.missing:
                self.log_info(f"    - {asset}")
        self.log_separator_line()
        self.log_issues(snapshot=snapshot)

        passed = True
        broken = snapshot.broken_references
        if broken:
            self.log_error(f"{len(broken)} broken reference(s) found.")
            passed = False
        if self.min_coverage is not None and coverage.ratio < self.min_coverage:
            self.log_error(
                f"Documentation coverage {coverage.ratio:.0%} is under the required "
                f"{self.min_coverage:.0%}."
            )
            passed = False
        return passed
