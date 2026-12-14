from itertools import groupby
from typing import Any, ClassVar

from nld.parameters import ExecutionParameterDefinition
from nld.service import EntityReferenceValidator, EntityTypeNames
from nld.task.base import StandardTask


class DataFlowValidateTask(StandardTask):
    """Validate that the entity references of the project resolve.

    Runs ``EntityReferenceValidator`` over every flow target structure and
    predecessor and both sides of every structure model link. A reference
    is only resolved when its flow runs, so a dangling one otherwise
    surfaces as a runtime failure, possibly long after it was committed.

    No catalog is read: a reference no structure of the project declares
    is an error. Returns ``False`` when one is found, so the command exits
    non-zero and gates CI without building the documentation site.
    """

    init_params: ClassVar[list[str | ExecutionParameterDefinition]] = []
    run_params: ClassVar[list[str | ExecutionParameterDefinition]] = []

    def __init__(
        self,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.execution_context.load_entities(
            entity_types=[
                EntityTypeNames.STRUCTURE,
                EntityTypeNames.DATA_FLOW_DEFINITION,
                EntityTypeNames.STRUCTURE_MODEL,
            ],
        )

    def run(self, **kwargs: Any) -> bool:
        """Report each unresolved reference under its asset."""
        registry = self.execution_context.entity_registry
        findings = EntityReferenceValidator(registry=registry).validate()
        flow_count = len(registry.get_data_flow_definition_dict())
        model_count = len(registry.get_structure_model_dict())

        self.log_info("Validating entity references:")
        self.log_separator_line()
        failed_assets = 0
        for subject, asset_findings in groupby(
            findings,
            key=lambda finding: finding.get_subject(),
        ):
            messages = [finding.message for finding in asset_findings]
            failed_assets += 1
            self.log_error(
                f"  FAIL  {subject} ({len(messages)} unresolved reference(s))",
            )
            for message in messages:
                self.log_error(f"          - {message}")
        if not findings:
            self.log_info(
                f"  All references of {flow_count} flow(s) and "
                f"{model_count} structure model(s) resolve",
            )
        self.log_separator_line()

        if findings:
            self.log_error(
                f"{len(findings)} unresolved reference(s) in {failed_assets} asset(s).",
            )
            return False
        return True
