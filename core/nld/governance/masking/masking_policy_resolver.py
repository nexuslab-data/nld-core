from typing import TYPE_CHECKING

from nld.exceptions import NldRuntimeException
from nld.governance.masking.masking_policy import (
    MaskingPolicy,
    build_masking_policy_declaration_id,
    split_masking_policy_declaration_id,
)
from nld.pydantic import NldBaseModel, NldNamespace
from nld.structure import (
    Field,
    FieldCharacterisationDefinitionAttributesNames,
    FieldCharacterisationDefinitionNames,
    Structure,
)

if TYPE_CHECKING:
    from nld.service.nld_entity_registry import NldEntityRegistry

MASKING_POLICY_ENTITY_TYPE = "masking_policy"


class ResolvedFieldMaskingPolicy(NldBaseModel):
    """The masking policy resolved for one sensitive field."""

    declaration_namespace: str
    policy: MaskingPolicy

    @property
    def declaration_id(self) -> str:
        """Id of the declaration that provided the policy."""
        return build_masking_policy_declaration_id(
            namespace=self.declaration_namespace,
            name=self.policy.name,
        )


class ResolvedMaskingPolicies(NldBaseModel):
    """Masking policies resolved for the sensitive fields of a structure."""

    fields: dict[str, ResolvedFieldMaskingPolicy] = {}
    unresolved_field_names: list[str] = []


class MaskingPolicyResolver:
    """Resolve which masking policy protects each sensitive field.

    A field naming a policy through the ``masking_policy`` attribute of its
    ``sensitive`` characterisation uses it, otherwise the nearest ``default``
    policy of the structure namespace hierarchy applies.
    """

    def __init__(self, registry: "NldEntityRegistry") -> None:
        self.registry = registry

    def resolve(
        self,
        structure: Structure,
        namespace: str,
    ) -> ResolvedMaskingPolicies:
        """Resolve the policy of every sensitive field of the structure."""
        resolved: dict[str, ResolvedFieldMaskingPolicy] = {}
        unresolved: list[str] = []
        default_declaration: ResolvedFieldMaskingPolicy | None = None
        default_looked_up = False
        for field in structure.get_all_fields():
            if not field.is_sensitive():
                continue
            policy_name = self._get_declared_policy_name(field=field)
            if policy_name is not None:
                resolved[field.name.lower()] = self._resolve_named_policy(
                    structure_name=structure.name,
                    field_name=field.name,
                    policy_name=policy_name,
                    namespace=namespace,
                )
                continue
            if not default_looked_up:
                default_declaration = self._find_default_policy(
                    structure_name=structure.name,
                    namespace=namespace,
                )
                default_looked_up = True
            if default_declaration is None:
                unresolved.append(field.name)
            else:
                resolved[field.name.lower()] = default_declaration
        return ResolvedMaskingPolicies(
            fields=resolved,
            unresolved_field_names=unresolved,
        )

    def get_declaration(self, declaration_id: str) -> MaskingPolicy | None:
        """Return the declared policy for ``<namespace>.<name>``, or None."""
        namespace, name = split_masking_policy_declaration_id(
            declaration_id=declaration_id,
        )
        storage = self.registry.entities.get(MASKING_POLICY_ENTITY_TYPE, {})
        model = storage.get(NldNamespace(namespace), {}).get(name)
        return model if isinstance(model, MaskingPolicy) else None

    def _get_declared_policy_name(self, field: Field) -> str | None:
        characterisation = field.get_characterisation(
            FieldCharacterisationDefinitionNames.SENSITIVE,
        )
        if characterisation is not None:
            attributes = characterisation.attributes or {}
            declared = attributes.get(
                FieldCharacterisationDefinitionAttributesNames.MASKING_POLICY,
            )
            if declared is not None:
                return str(declared)
        for sub_field in field.fields.values():
            declared_name = self._get_declared_policy_name(field=sub_field)
            if declared_name is not None:
                return declared_name
        return None

    def _resolve_named_policy(
        self,
        structure_name: str,
        field_name: str,
        policy_name: str,
        namespace: str,
    ) -> ResolvedFieldMaskingPolicy:
        try:
            wrapper = self.registry.get_entity(
                entity_type=MASKING_POLICY_ENTITY_TYPE,
                entity_key=policy_name,
                namespace=namespace,
                use_search_direction=True,
            )
        except (RuntimeError, ValueError) as exception:
            raise NldRuntimeException(
                f"Field '{field_name}' of structure '{structure_name}' names "
                f"masking policy '{policy_name}' which does not resolve from "
                f"namespace '{namespace}'. Declare it under "
                "governance/masking_policy/."
            ) from exception
        return ResolvedFieldMaskingPolicy(
            declaration_namespace=str(wrapper.namespace),
            policy=wrapper.model,
        )

    def _find_default_policy(
        self,
        structure_name: str,
        namespace: str,
    ) -> ResolvedFieldMaskingPolicy | None:
        storage = self.registry.entities.get(MASKING_POLICY_ENTITY_TYPE, {})
        for level_namespace in reversed(NldNamespace(namespace).hierarchy):
            defaults = [
                model
                for model in storage.get(level_namespace, {}).values()
                if isinstance(model, MaskingPolicy) and model.default
            ]
            if len(defaults) > 1:
                names = sorted(model.name for model in defaults)
                raise NldRuntimeException(
                    f"Structure '{structure_name}' has several default masking "
                    f"policies in namespace '{level_namespace}': {names}. "
                    "Keep one default per namespace."
                )
            if defaults:
                return ResolvedFieldMaskingPolicy(
                    declaration_namespace=str(level_namespace),
                    policy=defaults[0],
                )
        return None
