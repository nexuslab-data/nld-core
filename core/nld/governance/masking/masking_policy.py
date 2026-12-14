import re

from pydantic import Field as PydanticField
from pydantic import field_validator

from nld.pydantic import NldNamedBaseModel, NldNamespace, NldNamespacedBaseModelWrapper

MASKING_POLICY_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
MASKING_POLICY_ROLE_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def build_masking_policy_declaration_id(namespace: str, name: str) -> str:
    """Build the id of a declaration, e.g. ``sales.pii`` or ``pii`` at the root."""
    normalized_namespace = NldNamespace(namespace)
    if normalized_namespace.is_root:
        return name
    return f"{normalized_namespace}.{name}"


def split_masking_policy_declaration_id(declaration_id: str) -> tuple[str, str]:
    """Split ``sales.pii`` into ``("sales", "pii")``, root being ``(".", "pii")``."""
    namespace, separator, name = declaration_id.rpartition(".")
    if not separator:
        return NldNamespace.ROOT_VALUE, declaration_id
    return namespace, name


class MaskingPolicy(NldNamedBaseModel):
    """Declaration of a warehouse masking policy for sensitive fields.

    The policy is declared once and nld generates its body per engine: roles
    listed in ``unmasked_roles`` read clear values, every other role reads a
    masked value. The nearest declaration in the namespace hierarchy wins.
    """

    default: bool = PydanticField(
        default=False,
        description=(
            "Namespace default: applies to every sensitive field of the "
            "structures beneath this namespace"
        ),
    )
    description: str | None = PydanticField(
        default=None,
        description="What this policy protects",
    )
    unmasked_roles: list[str] = PydanticField(
        min_length=1,
        description="Warehouse roles that read clear values",
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        """Refuse names that cannot become a warehouse identifier."""
        if not MASKING_POLICY_NAME_PATTERN.match(value):
            raise ValueError(
                f"Masking policy name '{value}' must start with a letter and "
                "contain only letters, digits and underscores"
            )
        return value

    @field_validator("unmasked_roles")
    @classmethod
    def validate_unmasked_roles(cls, value: list[str]) -> list[str]:
        """Refuse role names that are not plain identifiers, they reach SQL."""
        for role in value:
            if not MASKING_POLICY_ROLE_PATTERN.match(role):
                raise ValueError(
                    f"Role '{role}' must be an unquoted identifier "
                    "(letters, digits, underscores and dollar signs)"
                )
        return value

    def get_normalized_roles(self) -> list[str]:
        """Return the roles upper-cased, de-duplicated and sorted."""
        return sorted({role.upper() for role in self.unmasked_roles})


class NamespacedMaskingPolicy(NldNamespacedBaseModelWrapper[MaskingPolicy]):
    """MaskingPolicy wrapped with namespace information."""
