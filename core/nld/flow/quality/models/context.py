from typing import Any

from pydantic import ConfigDict, Field

from nld.pydantic import NldBaseModel
from nld.structure import MASKED_VALUE


class DataQualityContext(NldBaseModel):
    """Runtime context handed to the quality rules for one flow target.

    Built once per run and owned by the quality service: the connector is
    the flow's target connector (typed loosely because connectors are not
    Pydantic models), ``table_path`` the qualified ``schema.table`` the
    write strategy targeted, and ``baseline_row_count`` the pre-write
    ``COUNT(*)`` captured for row-growth checks (None when not captured).
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    baseline_row_count: int | None = None
    connector: Any
    table_path: str
    sensitive_columns: set[str] = Field(
        default_factory=set,
        description=(
            "Lowercased names of the sensitive target columns, lowercased "
            "because engines disagree on identifier casing"
        ),
    )

    def mask_value(self, column: str | None, value: Any) -> Any:
        """Mask a value read from a sensitive column, keep any other value."""
        if (
            value is not None
            and column is not None
            and column.lower() in self.sensitive_columns
        ):
            return MASKED_VALUE
        return value
