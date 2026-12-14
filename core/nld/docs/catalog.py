import json
import os
from collections.abc import Iterator
from contextlib import contextmanager

from nld.docs.documentation import PROJECT_DOCUMENTATION_FILE_NAMES
from nld.docs.models import (
    ISSUE_KIND_BROKEN_REFERENCE,
    ISSUE_KIND_EXTERNAL_REFERENCE,
    NODE_TYPE_FLOW,
    NODE_TYPE_STRUCTURE,
    SNAPSHOT_SCHEMA_VERSION,
    STATE_SOURCE_API,
    STATE_SOURCE_FILE,
    STATE_SOURCE_NONE,
    DocsDocumentationBlock,
    DocsPlatformIndex,
    DocsSiteConfig,
    DocsSiteProject,
    DocsStructureSummary,
    ProjectSnapshot,
)
from nld.docs.platform_snapshot import platform_snapshot
from nld.docs.server.docs_server import API_STATE_PATH
from nld.docs.site.site_builder import (
    STATE_JSON_FILE_NAME,
    DocsSiteBuilder,
)
from nld.docs.snapshot_builder import ProjectSnapshotBuilder
from nld.docs.state.collector import LiveStateCollector
from nld.project import resolve_catalog_scheduling_graphs
from nld.project.project_catalog import NldProjectCatalog
from nld.project.project_exceptions import NldEnvironmentError
from nld.pydantic import NldBaseModel
from nld.scheduling import SchedulingGraph
from nld.task.context import NldExecutionContext, TaskRequest
from nld.task.context.env_var import CONFIG_FOLDER_PATH_ENV_VAR
from nld.task.context.variables import CONFIG_FOLDER_PATH, ROOT_FOLDER_PATH
from nld.utils import shared_structure_owner

PROJECT_CONFIG_FOLDER_NAME: str = ".nld"

CATALOG_INDEX_FILE_NAME: str = "index.html"
PLATFORM_INDEX_FILE_NAME: str = "platform_index.js"
PLATFORM_SITE_NAME: str = "platform"
PLATFORM_SITE_TITLE: str = "All products"
VIEW_WRITE_STRATEGY: str = "VIEW"
# What the landing page of earlier versions wrote at the root of a catalog.
RETIRED_ROOT_FILE_NAMES: tuple[str, ...] = ("platform.js",)


class CatalogProjectBuild(NldBaseModel):
    """One catalogued project, and where its site was written."""

    name: str
    # The project's display name, when it declares one.
    title: str | None = None
    path: str
    folder: str
    structures: int = 0
    flows: int = 0
    predecessors: list[str] = []


class CatalogProjectFailure(NldBaseModel):
    """One catalogued project that could not be documented."""

    name: str
    path: str
    error: str


def resolve_entry_path(
    catalog: NldProjectCatalog,
    catalog_folder_path: str,
    entry_path: str,
) -> str:
    """Resolve a catalogued project's path against the catalog file."""
    base = os.path.normpath(catalog_folder_path)
    if catalog.projects_base_path:
        base = os.path.join(base, catalog.projects_base_path)
    return os.path.abspath(os.path.join(base, entry_path))


@contextmanager
def _isolated_process_environment() -> Iterator[None]:
    """Keep the variables one project loads away from the next ones.

    Creating a context loads the project's ``.nld/.env`` into the process
    environment, where a value already present wins. Two projects declaring
    the same connection would then both be read through the first one's.
    """
    saved = dict(os.environ)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _project_params(project_root_folder_path: str) -> dict[str, str]:
    """Name the folders a catalogued project is loaded from.

    A context looks for its connections in the ``.nld`` folder of the working
    directory, which while a platform is built is the caller's: every project
    would be read through the same connections. Its own folder is therefore
    named, unless the configuration folder was set for the whole process.
    """
    params = {ROOT_FOLDER_PATH: project_root_folder_path}
    config_folder_path = os.path.join(
        project_root_folder_path, PROJECT_CONFIG_FOLDER_NAME
    )
    if CONFIG_FOLDER_PATH_ENV_VAR not in os.environ and os.path.isdir(
        config_folder_path
    ):
        params[CONFIG_FOLDER_PATH] = config_folder_path
    return params


def load_project_context(project_root_folder_path: str) -> NldExecutionContext:
    """Load one project, with its entities, in its own execution context.

    Each catalogued project is a separate nld project with its own
    configuration, connections and entity tree, so it gets its own context
    rather than being loaded into the caller's. A project cannot be loaded
    twice in one process, so the context is what the snapshot and the live
    state are later read through.
    """
    task_request = TaskRequest(
        execution_name="docs catalog build",
        params=_project_params(project_root_folder_path=project_root_folder_path),
    )
    with _isolated_process_environment():
        context = NldExecutionContext(
            task_request=task_request,
            with_project=True,
        )
        with context:
            context.load_entities()
    return context


def build_snapshot_in_context(
    context: NldExecutionContext,
    environment: str | None = None,
    external_structures: dict[str, str] | None = None,
    upstream_graphs: dict[str, dict[str, SchedulingGraph]] | None = None,
) -> ProjectSnapshot:
    """Document a project already loaded in its context.

    ``upstream_graphs`` are the resolved scheduling graphs of the catalog,
    by environment then nld project name: with them, a task waiting for
    another product's task gets that task's calendar.
    """
    with context:
        return ProjectSnapshotBuilder(
            execution_context=context,
            environment=environment,
            external_structures=external_structures,
            upstream_graphs=upstream_graphs,
        ).build()


def load_project(
    project_root_folder_path: str,
    environment: str | None = None,
    external_structures: dict[str, str] | None = None,
) -> tuple[NldExecutionContext, ProjectSnapshot]:
    """Load one project in its own execution context and document it.

    The context is returned with the snapshot because reading the live
    state needs it, and a project cannot be loaded twice in one process.
    """
    context = load_project_context(
        project_root_folder_path=project_root_folder_path,
    )
    snapshot = build_snapshot_in_context(
        context,
        environment=environment,
        external_structures=external_structures,
    )
    return context, snapshot


def build_project_snapshot(
    project_root_folder_path: str,
    environment: str | None = None,
    external_structures: dict[str, str] | None = None,
) -> ProjectSnapshot:
    """Build one project's snapshot, for a caller that needs nothing else."""
    _, snapshot = load_project(
        project_root_folder_path=project_root_folder_path,
        environment=environment,
        external_structures=external_structures,
    )
    return snapshot


def _table_location(structure: DocsStructureSummary) -> tuple[str, str, str] | None:
    """Return the table a structure is, when its project maps its namespace."""
    if not structure.database_name or not structure.schema_name:
        return None
    return (
        structure.database_name.lower(),
        structure.schema_name.lower(),
        structure.name.lower(),
    )


def _link_shared_tables(
    index: DocsPlatformIndex,
    located: dict[tuple[str, str, str], list[tuple[str, str]]],
    writers: dict[tuple[str, str], list[str]],
    readers: dict[tuple[str, str], list[str]],
) -> None:
    """Join a table one product writes to the copies other products declare.

    A product reading another's table often declares it again, under a
    namespace of its own mapped to the same schema: two structure ids, one
    table. The table, not the id, is what the data goes through, so the
    copy is written by the flow writing the original, and the flows reading
    the copy read the original - which lets the lineage of an execution
    cross from one product to the next. A copy its own product also writes
    is a table of two writers, left as declared.
    """
    for declarations in located.values():
        written = [
            (project, structure_id, flow_id)
            for project, structure_id in declarations
            for flow_id in writers.get((project, structure_id), [])
        ]
        if not written:
            continue
        for project, structure_id in declarations:
            if writers.get((project, structure_id)):
                continue
            for writer_project, written_id, flow_id in written:
                if writer_project == project:
                    continue
                index.writes.append((flow_id, structure_id))
                for reader in readers.get((project, structure_id), []):
                    index.reads.append((written_id, reader))


def _link_shared_references(
    index: DocsPlatformIndex,
    writers: dict[tuple[str, str], list[str]],
    readers: dict[tuple[str, str], list[str]],
) -> None:
    """Join what a product reads by another product's id to that product.

    Declared or not, a structure a product reads but never writes, named
    after a structure of another product (see ``shared_structure_owner``),
    is written by the flows writing that structure, and read from it.
    """
    for (project, structure_id), flow_ids in readers.items():
        if writers.get((project, structure_id)):
            continue
        resolved = shared_structure_owner(
            reference=structure_id,
            owners=index.structures,
            project_name=project,
        )
        if resolved is None:
            continue
        owner, owner_id = resolved
        for writer in writers.get((owner, owner_id), []):
            index.writes.append((writer, structure_id))
        for flow_id in flow_ids:
            index.reads.append((owner_id, flow_id))


def reconcile_external_references(
    snapshot: ProjectSnapshot,
    owners: dict[str, str],
    project_name: str,
) -> None:
    """Re-read a project's unresolved references knowing the platform.

    A reference another catalogued project declares is external and
    expected - a refined layer reading its acquisition layer is the
    normal shape of a platform - so it stops being an error and the node
    stops being drawn as undeclared. One nobody declares stays broken.
    See ``shared_structure_owner`` for how a reference finds its owner.
    """
    for issue in snapshot.issues:
        if issue.kind != ISSUE_KIND_BROKEN_REFERENCE or issue.reference is None:
            continue
        resolved = shared_structure_owner(
            reference=issue.reference,
            owners=owners,
            project_name=project_name,
        )
        if resolved is None:
            continue
        owner, owner_id = resolved
        declared_as = "" if owner_id == issue.reference else f" as '{owner_id}'"
        issue.kind = ISSUE_KIND_EXTERNAL_REFERENCE
        issue.message = issue.message.replace(
            ", which does not exist",
            f", declared by project '{owner}'{declared_as}",
        )

    for node in snapshot.lineage.nodes:
        if not node.missing:
            continue
        resolved = shared_structure_owner(
            reference=node.node_id,
            owners=owners,
            project_name=project_name,
        )
        if resolved is None:
            continue
        node.missing = False
        node.external = True
        node.external_project, owner_id = resolved
        node.external_id = owner_id if owner_id != node.node_id else None


def collect_catalog_structure_owners(
    catalog_folder_path: str,
    environment: str | None = None,
    exclude_root: str | None = None,
) -> dict[str, str]:
    """Map every structure of a catalog to the project declaring it.

    ``exclude_root`` drops the project being documented, so its own
    structures are never mistaken for someone else's.
    """
    catalog = NldProjectCatalog.from_yaml(root_path=catalog_folder_path)
    excluded = os.path.abspath(exclude_root) if exclude_root else None
    owners: dict[str, str] = {}
    for name in catalog.entry_names:
        entry = catalog.get_entry(name)
        if entry is None:
            continue
        project_root = resolve_entry_path(
            catalog=catalog,
            catalog_folder_path=catalog_folder_path,
            entry_path=entry.path,
        )
        if excluded is not None and project_root == excluded:
            continue
        try:
            snapshot = build_project_snapshot(
                project_root_folder_path=project_root,
                environment=environment,
            )
        except Exception:  # noqa: BLE001 - an unloadable project contributes none
            continue
        for structure in snapshot.structures:
            owners.setdefault(structure.node_id, name)
    return owners


class CatalogSiteBuilder:
    """Builds one site per catalogued project, under a shared root.

    A platform is several nld projects, and a reader should not have to know
    which one holds the table they are looking for. Every project keeps its
    own self-contained site in a subfolder - so a project can still be built
    and read on its own - and the root is the same site drawn from every
    product merged (see ``platform_snapshot``): one lineage across products,
    a product selected the way a namespace is.

    With a ``state_source``, every site shows the live state, the root each
    product's merged. ``file`` collects every project's live state now and
    writes it beside its site; ``api`` leaves it to a server, which reads it
    through ``collectors``.
    """

    def __init__(
        self,
        catalog: NldProjectCatalog,
        catalog_folder_path: str,
        target_folder_path: str,
        environment: str | None = None,
        base_url: str | None = None,
        state_source: str = STATE_SOURCE_NONE,
        profile_name: str | None = None,
        runs_per_flow: int | None = None,
    ) -> None:
        self.catalog = catalog
        self.catalog_folder_path = catalog_folder_path
        self.target_folder_path = target_folder_path
        self.environment = environment
        self.base_url = base_url
        self.state_source = state_source
        self.profile_name = profile_name
        self.runs_per_flow = runs_per_flow
        self.failures: list[CatalogProjectFailure] = []
        self.state_failures: list[CatalogProjectFailure] = []
        self.snapshots: dict[str, ProjectSnapshot] = {}
        self.collectors: dict[str, LiveStateCollector] = {}

    def build(self) -> list[CatalogProjectBuild]:
        """Build every catalogued project, and the index linking them.

        A project that cannot be loaded - most often because an entity
        model it declares lives in a package this environment does not
        have - is recorded and skipped. One unbuildable product must not
        cost the platform its documentation.
        """
        os.makedirs(self.target_folder_path, exist_ok=True)
        builds: list[CatalogProjectBuild] = []
        self.failures = []
        self.state_failures = []
        self.collectors = {}

        # Every project is loaded exactly once. Loading one twice would
        # re-register the custom quality rules and incremental types it
        # declares into a process-global registry, and the second
        # registration is refused - so cross-project references are
        # reconciled afterwards, from the snapshots already in hand,
        # rather than by a second pass. Every project is loaded before any
        # snapshot is built: the scheduling graphs of the whole catalog
        # give a task that waits for another product its calendar.
        snapshots: dict[str, ProjectSnapshot] = {}

        loaded: list[tuple[str, str, NldExecutionContext]] = []
        for name in self.catalog.entry_names:
            entry = self.catalog.get_entry(name)
            if entry is None:
                continue
            project_root = resolve_entry_path(
                catalog=self.catalog,
                catalog_folder_path=self.catalog_folder_path,
                entry_path=entry.path,
            )
            try:
                context = load_project_context(
                    project_root_folder_path=project_root,
                )
            except Exception as error:  # noqa: BLE001 - one project must not stop all
                self._record_failure(
                    name=name,
                    path=project_root,
                    error=error,
                )
                continue
            loaded.append((name, project_root, context))

        catalog_graphs = self._resolve_catalog_graphs(
            contexts={name: context for name, _, context in loaded},
        )
        for name, project_root, context in loaded:
            try:
                snapshot = build_snapshot_in_context(
                    context,
                    environment=self.environment,
                    upstream_graphs=catalog_graphs,
                )
            except Exception as error:  # noqa: BLE001 - one project must not stop all
                self._record_failure(
                    name=name,
                    path=project_root,
                    error=error,
                )
                continue
            snapshots[name] = snapshot
            self._prepare_state(
                name=name,
                path=project_root,
                context=context,
                snapshot=snapshot,
            )
            builds.append(
                CatalogProjectBuild(
                    name=name,
                    title=snapshot.project.display_name,
                    path=project_root,
                    folder=_folder_name(name=name),
                    structures=len(snapshot.structures),
                    flows=len(snapshot.flows),
                    predecessors=self.catalog.predecessors_of(name),
                )
            )

        owners: dict[str, str] = {}
        for name, snapshot in snapshots.items():
            for structure in snapshot.structures:
                owners.setdefault(structure.node_id, name)

        for build in builds:
            snapshot = snapshots[build.name]
            reconcile_external_references(
                snapshot=snapshot,
                owners=owners,
                project_name=build.name,
            )
            site_builder = DocsSiteBuilder(
                target_folder_path=os.path.join(self.target_folder_path, build.folder),
            )
            config = self._site_config(build=build, builds=builds)
            collector = self.collectors.get(build.name)
            if collector is not None and self.state_source == STATE_SOURCE_FILE:
                state = collector.collect()
                config.state_generated_at = state.collected_at
                if not state.available:
                    self.state_failures.append(
                        CatalogProjectFailure(
                            name=build.name,
                            path=build.path,
                            error=state.message or "No backend could be reached.",
                        )
                    )
            else:
                state = None
            site_builder.build(
                snapshot=snapshot,
                config=config,
            )
            if state is not None:
                site_builder.write_state(state=state)

        self.snapshots = snapshots
        index = self.platform_index(builds=builds, snapshots=snapshots)
        self._write_platform_index(index=index)
        self._write_platform_site(builds=builds, snapshots=snapshots, index=index)
        return builds

    def _record_failure(
        self,
        name: str,
        path: str,
        error: Exception,
    ) -> None:
        """Record a project that could not be loaded or documented."""
        self.failures.append(
            CatalogProjectFailure(
                name=name,
                path=path,
                error=f"{type(error).__name__}: {error}",
            )
        )

    @staticmethod
    def _resolve_catalog_graphs(
        contexts: dict[str, NldExecutionContext],
    ) -> dict[str, dict[str, SchedulingGraph]]:
        """Resolve the scheduling graphs of every loaded project, per environment.

        Each environment a flow task of the catalog declares is resolved
        across the catalog, so an external predecessor gets the calendar of
        the task it names in the product it names.
        """
        environments = sorted(
            {
                environment_name
                for context in contexts.values()
                for namespaced in context.entity_registry.get_flow_task_dict().values()
                for environment_name in namespaced.model.environments
            }
        )
        projects = {name: context.project for name, context in contexts.items()}
        return {
            environment_name: resolve_catalog_scheduling_graphs(
                projects,
                environment=environment_name,
            )
            for environment_name in environments
        }

    def _prepare_state(
        self,
        name: str,
        path: str,
        context: NldExecutionContext,
        snapshot: ProjectSnapshot,
    ) -> None:
        """Keep what reading a project's live state will need.

        A project that does not declare the environment asked for is left
        without a state, with the reason, rather than read from another one.
        """
        if self.state_source == STATE_SOURCE_NONE:
            return
        try:
            self.collectors[name] = LiveStateCollector.for_environment(
                execution_context=context,
                snapshot=snapshot,
                environment=self.environment,
                profile_name=self.profile_name,
                runs_per_flow=self.runs_per_flow,
            )
        except NldEnvironmentError as error:
            self.state_failures.append(
                CatalogProjectFailure(
                    name=name,
                    path=path,
                    error=str(error),
                )
            )

    def _state_url(
        self,
        build: CatalogProjectBuild,
        prefix: str,
    ) -> str | None:
        """Where a project's live state is read, relative to a page."""
        state_path = {
            STATE_SOURCE_API: API_STATE_PATH,
            STATE_SOURCE_FILE: f"/{STATE_JSON_FILE_NAME}",
        }.get(self.state_source)
        if state_path is None or build.name not in self.collectors:
            return None
        return f"{prefix}{build.folder}{state_path}"

    def _site_config(
        self,
        build: CatalogProjectBuild,
        builds: list[CatalogProjectBuild],
    ) -> DocsSiteConfig:
        """Describe one project's site, the other projects included."""
        return DocsSiteConfig(
            base_url=self.base_url or ".",
            state_source=(
                self.state_source
                if build.name in self.collectors
                else STATE_SOURCE_NONE
            ),
            project_name=build.name,
            platform_href=f"../{CATALOG_INDEX_FILE_NAME}",
            platform_index_href=f"../{PLATFORM_INDEX_FILE_NAME}",
            projects=[
                DocsSiteProject(
                    name=other.name,
                    title=other.title,
                    href=f"../{other.folder}/index.html",
                    structures=other.structures,
                    flows=other.flows,
                    state_url=self._state_url(build=other, prefix="../"),
                )
                for other in builds
            ],
        )

    def platform_config(
        self,
        builds: list[CatalogProjectBuild],
    ) -> DocsSiteConfig:
        """Describe the root site: the products, and where each state lives."""
        messages = {failure.name: failure.error for failure in self.state_failures}
        return DocsSiteConfig(
            base_url=self.base_url or ".",
            state_source=self.state_source,
            platform=True,
            projects=[
                DocsSiteProject(
                    name=build.name,
                    title=build.title,
                    href=f"./{build.folder}/index.html",
                    structures=build.structures,
                    flows=build.flows,
                    predecessors=build.predecessors,
                    state_url=self._state_url(build=build, prefix="./"),
                    state_message=(
                        messages.get(build.name)
                        if build.name not in self.collectors
                        else None
                    ),
                )
                for build in builds
            ],
        )

    def platform_index(
        self,
        builds: list[CatalogProjectBuild],
        snapshots: dict[str, ProjectSnapshot],
    ) -> DocsPlatformIndex:
        """Gather what every site needs to know of the other projects.

        Only what a project declares is listed under it: a structure it
        reads from another project is that project's, and each flow edge is
        taken from the snapshot of the project running the flow.
        """
        index = DocsPlatformIndex(
            projects=[
                DocsSiteProject(
                    name=build.name,
                    title=build.title,
                    href=f"./{build.folder}/index.html",
                    structures=build.structures,
                    flows=build.flows,
                )
                for build in builds
            ],
        )
        views: set[str] = set()
        located: dict[tuple[str, str, str], list[tuple[str, str]]] = {}
        writers: dict[tuple[str, str], list[str]] = {}
        readers: dict[tuple[str, str], list[str]] = {}
        for build in builds:
            snapshot = snapshots[build.name]
            own_flows = {flow.node_id for flow in snapshot.flows}
            for structure in snapshot.structures:
                index.structures.setdefault(structure.node_id, build.name)
                location = _table_location(structure=structure)
                if location is not None:
                    located.setdefault(location, []).append(
                        (build.name, structure.node_id)
                    )
            for flow in snapshot.flows:
                index.flows.setdefault(flow.node_id, build.name)
                if (flow.write_strategy or "").upper() == VIEW_WRITE_STRATEGY:
                    views.add(flow.node_id)
            for edge in snapshot.lineage.edges:
                source_type, _, source_id = edge.source.partition(":")
                target_type, _, target_id = edge.target.partition(":")
                if (
                    source_type == NODE_TYPE_FLOW
                    and target_type == NODE_TYPE_STRUCTURE
                    and source_id in own_flows
                ):
                    index.writes.append((source_id, target_id))
                    writers.setdefault((build.name, target_id), []).append(source_id)
                elif (
                    source_type == NODE_TYPE_STRUCTURE
                    and target_type == NODE_TYPE_FLOW
                    and target_id in own_flows
                ):
                    index.reads.append((source_id, target_id))
                    readers.setdefault((build.name, source_id), []).append(target_id)
        index.views = sorted(views)
        _link_shared_tables(
            index=index,
            located=located,
            writers=writers,
            readers=readers,
        )
        _link_shared_references(index=index, writers=writers, readers=readers)
        index.writes = list(dict.fromkeys(index.writes))
        index.reads = list(dict.fromkeys(index.reads))
        return index

    def _write_platform_index(self, index: DocsPlatformIndex) -> str:
        """Write the platform index every site of the catalog loads."""
        path = os.path.join(self.target_folder_path, PLATFORM_INDEX_FILE_NAME)
        payload = json.dumps(
            index.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        with open(path, "w", encoding="utf-8") as file_handle:
            file_handle.write("window.NLD_DOCS_PLATFORM_INDEX = " + payload + ";\n")
        return path

    def _catalog_documentation(self) -> list[DocsDocumentationBlock]:
        """Return the catalog folder's README, the platform's own page."""
        for file_name in PROJECT_DOCUMENTATION_FILE_NAMES:
            path = os.path.join(self.catalog_folder_path, file_name)
            if not os.path.isfile(path):
                continue
            try:
                with open(path, encoding="utf-8") as file_handle:
                    content = file_handle.read()
            except OSError:
                continue
            return [DocsDocumentationBlock(content=content, source_path=file_name)]
        return []

    def _write_platform_site(
        self,
        builds: list[CatalogProjectBuild],
        snapshots: dict[str, ProjectSnapshot],
        index: DocsPlatformIndex,
    ) -> list[str]:
        """Write the root site, drawn from every product's snapshot merged.

        Its state is not collected again: the page reads each product's
        where the product publishes it, so a product whose backend is down
        costs the platform that product's state only.
        """
        for file_name in RETIRED_ROOT_FILE_NAMES:
            retired = os.path.join(self.target_folder_path, file_name)
            if os.path.isfile(retired):
                os.remove(retired)
        merged = platform_snapshot(
            snapshots=snapshots,
            index=index,
            name=PLATFORM_SITE_NAME,
            title=PLATFORM_SITE_TITLE,
            environment=self.environment,
            failures={failure.name: failure.error for failure in self.failures},
            documentation=self._catalog_documentation(),
        )
        return DocsSiteBuilder(target_folder_path=self.target_folder_path).build(
            snapshot=merged,
            config=self.platform_config(builds=builds),
        )


def _folder_name(name: str) -> str:
    """Return a filesystem-safe folder name for a project."""
    return "".join(
        character if character.isalnum() or character in "-_" else "-"
        for character in name
    )


__all__ = [
    "CATALOG_INDEX_FILE_NAME",
    "CatalogProjectBuild",
    "CatalogProjectFailure",
    "CatalogSiteBuilder",
    "SNAPSHOT_SCHEMA_VERSION",
    "build_project_snapshot",
    "load_project",
    "resolve_entry_path",
]
