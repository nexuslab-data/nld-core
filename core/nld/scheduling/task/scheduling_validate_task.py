import os
from typing import Any, ClassVar

from nld.misc import FindingSeverity
from nld.parameters import ExecutionParameterDefinition
from nld.project import collect_catalog_writers, resolve_catalog_scheduling_graphs
from nld.scheduling.scheduling_exceptions import NldSchedulingValidationError
from nld.scheduling.services import SchedulingGraph, SchedulingValidator
from nld.service import EntityTypeNames
from nld.task.base import StandardTask
from nld.task.context import load_catalog_projects


class SchedulingValidateTask(StandardTask):
    """Validate the scheduling graph of a single environment.

    Resolves every flow reference and asserts the environment's trigger graph
    is acyclic, raising on the first problem. It then checks the calendars in
    the environment's scheduling timezone and logs one line per finding:
    errors (a cron outside the portable subset, an ``at_least`` rule asking
    for more predecessors than the task has, a ``previous_period`` alignment
    on a predecessor that runs on demand) make the command fail, while
    warnings (a cadence below the declared frequency, a missing frequency,
    ``same_period`` predecessors without a shared calendar, no timezone, a
    flow-triggered task whose predecessors do not build an object its flow
    reads) are only reported. The last one is configurable per namespace
    (``read_builder_check``: warning, error or off); it checks the external
    predecessors only with ``--catalog``, the folder holding
    ``nld_project_catalog.yml``, which gives access to the other products.
    The environment is resolved with the precedence ``--env`` ->
    ``NLD__ENVIRONMENT`` -> ``environments.default``.
    """

    init_params: ClassVar[list[str | ExecutionParameterDefinition]] = [
        ExecutionParameterDefinition(
            name="environment",
            mandatory=False,
        ),
        ExecutionParameterDefinition(
            name="catalog",
            mandatory=False,
        ),
    ]
    run_params: ClassVar[list[str | ExecutionParameterDefinition]] = []

    def __init__(
        self,
        environment: str | None = None,
        catalog: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.environment = environment
        self.catalog_folder_path = os.path.abspath(catalog) if catalog else None
        self.execution_context.load_entities(
            entity_types=[
                EntityTypeNames.DATA_FLOW_DEFINITION,
                EntityTypeNames.FLOW_TASK,
            ],
        )

    def run(self, **kwargs: Any) -> bool:
        """Resolve and validate the environment's scheduling graph.

        Raises:
            NldSchedulingValidationError: If a finding is an error.
        """
        environments = self.execution_context.project.environments
        environment = environments.resolve_name(
            requested=self.environment,
        )
        upstream_graphs: dict[str, SchedulingGraph] | None = None
        upstream_writers: dict[str, dict[str, str]] | None = None
        if self.catalog_folder_path is not None:
            projects = load_catalog_projects(
                self.catalog_folder_path,
                entity_types=[
                    EntityTypeNames.DATA_FLOW_DEFINITION,
                    EntityTypeNames.FLOW_TASK,
                ],
                exclude_root=self.execution_context.get_nld_root_folder_path(),
            )
            self.execution_context.set_current()
            upstream_graphs = resolve_catalog_scheduling_graphs(
                projects,
                environment=environment,
            )
            upstream_writers = collect_catalog_writers(projects)
        project = self.execution_context.project
        validator = SchedulingValidator(
            environment=environment,
            registry=self.execution_context.entity_registry,
            timezone=environments.get_scheduling_timezone(environment),
            upstream_graphs=upstream_graphs,
            project_name=project.name,
            scheduling_namespace_config=project.scheduling_namespace_config,
            upstream_writers=upstream_writers,
        )
        graph = validator.validate()
        if self.catalog_folder_path is None and len(graph.node_ids) > len(
            graph.local_node_ids()
        ):
            self.log_info(
                "External predecessors are not checked against the objects their "
                "flows read: pass --catalog <folder holding "
                "nld_project_catalog.yml>."
            )
        findings = validator.collect_findings(graph=graph)

        error_count = 0
        warning_count = 0
        for finding in findings:
            if finding.severity == FindingSeverity.ERROR:
                error_count += 1
                self.log_error(finding.render_line())
            else:
                warning_count += 1
                self.log_warn(finding.render_line())
        if error_count:
            raise NldSchedulingValidationError(
                environment=environment,
                error_count=error_count,
            )

        self.log_info(
            f"Scheduling for environment '{environment}' is valid: "
            f"{len(graph.node_ids)} scheduled task(s), no cycles, "
            f"{warning_count} warning(s)."
        )
        return True
