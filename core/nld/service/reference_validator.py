from pydantic import Field

from nld.misc import FindingSeverity, ValidationFinding
from nld.pydantic import NldNamespace
from nld.service.nld_entity_registry import NldEntityRegistry

ASSET_TYPE_FLOW: str = "flow"
ASSET_TYPE_STRUCTURE_MODEL: str = "structure_model"


class EntityReferenceValidationFinding(ValidationFinding):
    """A reference from an entity to a structure the project does not declare.

    Adds the referencing asset type and the reference as written on top of
    the shared ValidationFinding context; ``entity`` holds the id of the
    referencing entity. A reference another catalogued project declares
    names that project in ``external_project`` and carries the ``info``
    severity: on a platform it is expected, not broken.
    """

    asset_type: str = Field(
        description="Type of the referencing asset (flow or structure_model)",
    )
    external_project: str | None = Field(
        default=None,
        description="Catalogued project declaring the referenced structure",
    )
    reference: str = Field(
        description="The unresolved reference, as written in the asset",
    )

    def get_subject(self) -> str:
        """Locate the finding on its asset, e.g. ``flow:sales.load_orders``."""
        return f"{self.asset_type}:{self.entity}"


def reference_exists(
    reference: str,
    namespace: str,
    known_ids: set[str],
) -> bool:
    """Whether an entity reference resolves, relative or fully qualified.

    A reference written inside a namespace may name a sibling by its bare
    name, so it resolves against the declaring namespace and then up its
    hierarchy, the way the registry resolves it - checking the fully
    qualified form alone reports every relative reference as broken.

    Example:
        From namespace ``sales.orders``, ``customers`` resolves when
        ``customers``, ``sales.orders.customers`` or ``sales.customers``
        is declared.
    """
    if reference in known_ids:
        return True
    for level in reversed(NldNamespace(namespace).hierarchy):
        if level.is_root:
            continue
        if f"{level}.{reference}" in known_ids:
            return True
    return False


class EntityReferenceValidator:
    """Reports the entity references that resolve to no declared structure.

    The registry loads entities without checking what they point at, and a
    reference is resolved lazily, when its flow runs. A renamed or misplaced
    structure therefore leaves flows and model links dangling until a run
    fails, which on a rarely scheduled flow can go unnoticed for long. So
    the validator checks, from the repository alone, every flow target and
    predecessor and both sides of every structure model link.

    Only a platform build knows the other projects: ``external_structures``
    maps a structure id to the catalogued project declaring it, and a
    reference found there is reported as external rather than broken.
    Without it every unresolved reference is an error, so a standalone
    project keeps its strict gate and a platform one earns the distinction
    by naming its catalog.
    """

    def __init__(
        self,
        registry: NldEntityRegistry,
        external_structures: dict[str, str] | None = None,
    ) -> None:
        self.external_structures = external_structures or {}
        self.registry = registry

    def validate(self) -> list[EntityReferenceValidationFinding]:
        """Return one finding per unresolved reference, flows first."""
        structure_ids = {
            namespaced.id for namespaced in self.registry.get_structure_dict().values()
        }
        return [
            *self._validate_flows(structure_ids=structure_ids),
            *self._validate_structure_models(structure_ids=structure_ids),
        ]

    def _validate_flows(
        self,
        structure_ids: set[str],
    ) -> list[EntityReferenceValidationFinding]:
        """Check the target structure and the predecessors of every flow."""
        findings: list[EntityReferenceValidationFinding] = []
        flow_wrappers = sorted(
            self.registry.get_data_flow_definition_dict().values(),
            key=lambda namespaced: namespaced.id,
        )
        for namespaced in flow_wrappers:
            flow_definition = namespaced.model
            namespace = str(namespaced.namespace)
            if flow_definition.target_structure is not None:
                target_structure = str(flow_definition.target_structure)
                if not reference_exists(
                    reference=target_structure,
                    namespace=namespace,
                    known_ids=structure_ids,
                ):
                    findings.append(
                        self._build_finding(
                            asset_type=ASSET_TYPE_FLOW,
                            entity=namespaced.id,
                            reference=target_structure,
                            description=f"target structure '{target_structure}'",
                        )
                    )
            for predecessor_name, predecessor in flow_definition.predecessors.items():
                full_path = str(predecessor.full_path)
                if reference_exists(
                    reference=full_path,
                    namespace=namespace,
                    known_ids=structure_ids,
                ):
                    continue
                findings.append(
                    self._build_finding(
                        asset_type=ASSET_TYPE_FLOW,
                        entity=namespaced.id,
                        reference=full_path,
                        description=(
                            f"predecessor '{predecessor_name}' points at '{full_path}'"
                        ),
                    )
                )
        return findings

    def _validate_structure_models(
        self,
        structure_ids: set[str],
    ) -> list[EntityReferenceValidationFinding]:
        """Check both structures of every structure model link."""
        findings: list[EntityReferenceValidationFinding] = []
        model_wrappers = sorted(
            self.registry.get_structure_model_dict().values(),
            key=lambda namespaced: namespaced.id,
        )
        for namespaced in model_wrappers:
            namespace = str(namespaced.namespace)
            for link_name, link in namespaced.model.links.items():
                for side_reference in (
                    str(link.left_structure),
                    str(link.right_structure),
                ):
                    if reference_exists(
                        reference=side_reference,
                        namespace=namespace,
                        known_ids=structure_ids,
                    ):
                        continue
                    findings.append(
                        self._build_finding(
                            asset_type=ASSET_TYPE_STRUCTURE_MODEL,
                            entity=namespaced.id,
                            reference=side_reference,
                            description=(
                                f"link '{link_name}' references '{side_reference}'"
                            ),
                        )
                    )
        return findings

    def _build_finding(
        self,
        asset_type: str,
        entity: str,
        reference: str,
        description: str,
    ) -> EntityReferenceValidationFinding:
        """Build the finding of a reference the project cannot resolve itself.

        Resolved by another catalogued project it is external and expected,
        a refined layer reading its acquisition layer being the normal shape
        of a platform. Resolved nowhere it is broken.
        """
        owner = self.external_structures.get(reference)
        if owner is not None:
            return EntityReferenceValidationFinding(
                asset_type=asset_type,
                entity=entity,
                external_project=owner,
                message=f"{description}, declared by project '{owner}'",
                reference=reference,
                severity=FindingSeverity.INFO,
            )
        return EntityReferenceValidationFinding(
            asset_type=asset_type,
            entity=entity,
            message=f"{description}, which does not exist",
            reference=reference,
            severity=FindingSeverity.ERROR,
        )
