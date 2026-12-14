from nld.project.project import Project
from nld.scheduling import (
    FlowTrigger,
    NldSchedulingError,
    SchedulingGraph,
    SchedulingResolver,
    build_structure_writer_index,
)


def resolve_catalog_scheduling_graphs(
    projects: dict[str, Project],
    environment: str,
) -> dict[str, SchedulingGraph]:
    """Resolve the scheduling graph of every project of a catalog.

    A single project sees its external predecessors as ``unknown``, since it
    cannot load the other products. Across a catalog, each project is resolved
    after the projects its FlowTasks reference through external predecessors in
    ``environment`` (depth first, in name order), and those resolved graphs are
    handed to its resolver, so an external node gets the calendar and the
    cadence of the upstream task. Each project's crons are evaluated in its own
    scheduling timezone for ``environment``.

    A project in a cycle of projects sees the other side as ``unknown``. A
    project whose resolution raises ``NldSchedulingError`` is left out, and the
    projects consuming it see it as ``unknown``.

    Args:
        projects: The loaded projects, as ``load_catalog_projects`` returns them.
        environment: The environment to resolve every project in.

    Returns:
        The resolved graphs, keyed by nld project name (``Project.name``), the
        value external predecessors name in ``nld_project``.

    Example:
        >>> projects = load_catalog_projects(
        ...     catalog_dir,
        ...     entity_types=[
        ...         EntityTypeNames.DATA_FLOW_DEFINITION,
        ...         EntityTypeNames.FLOW_TASK,
        ...     ],
        ... )  # doctest: +SKIP
        >>> graphs = resolve_catalog_scheduling_graphs(
        ...     projects,
        ...     environment="prd",
        ... )  # doctest: +SKIP
        >>> business = graphs["business"]  # doctest: +SKIP
        >>> business.get_derived_cadence("acquisition.ingest")  # doctest: +SKIP
        <ScheduleCadence.DAILY: 'daily'>
    """
    projects_by_name = {project.name: project for project in projects.values()}
    graphs: dict[str, SchedulingGraph] = {}
    started: set[str] = set()
    for name in sorted(projects_by_name):
        _resolve_project(
            name,
            projects_by_name=projects_by_name,
            environment=environment,
            graphs=graphs,
            started=started,
        )
    return graphs


def _resolve_project(
    name: str,
    projects_by_name: dict[str, Project],
    environment: str,
    graphs: dict[str, SchedulingGraph],
    started: set[str],
) -> None:
    """Resolve a project after the projects it references, once."""
    if name in started:
        return
    started.add(name)
    project = projects_by_name[name]
    for upstream_name in _list_referenced_projects(
        project,
        environment=environment,
    ):
        if upstream_name in projects_by_name:
            _resolve_project(
                upstream_name,
                projects_by_name=projects_by_name,
                environment=environment,
                graphs=graphs,
                started=started,
            )
    resolver = SchedulingResolver(
        environment=environment,
        registry=project.entity_registry,
        timezone=project.environments.get_scheduling_timezone(environment),
        upstream_graphs=graphs,
    )
    try:
        graphs[name] = resolver.resolve()
    except NldSchedulingError:
        return


def _list_referenced_projects(project: Project, environment: str) -> list[str]:
    """Return the sorted projects a project's external predecessors name."""
    referenced: set[str] = set()
    for flow_task in project.entity_registry.get_flow_task_dict().values():
        env_scheduling = flow_task.model.for_environment(environment)
        trigger = env_scheduling.trigger if env_scheduling is not None else None
        if not isinstance(trigger, FlowTrigger):
            continue
        referenced.update(
            predecessor.nld_project
            for predecessor in trigger.get_all_predecessors()
            if predecessor.external and predecessor.nld_project is not None
        )
    return sorted(referenced)


def collect_catalog_writers(
    projects: dict[str, Project],
) -> dict[str, dict[str, str]]:
    """Index the structures every project of a catalog writes.

    Args:
        projects: The loaded projects, as ``load_catalog_projects`` returns them.

    Returns:
        For each nld project name (``Project.name``), the id of every
        structure one of its flows writes, mapped to the id of that flow.
    """
    return {
        project.name: build_structure_writer_index(
            flows=project.entity_registry.get_data_flow_definition_dict().values(),
        )
        for project in projects.values()
    }
