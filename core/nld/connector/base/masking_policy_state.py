from nld.pydantic import NldBaseModel


class LiveMaskingPolicy(NldBaseModel):
    """A masking policy nld manages, as it exists in the warehouse."""

    comment: str
    name: str


class MaskingPolicyState(NldBaseModel):
    """The masking state of one schema, read from the warehouse.

    ``attachments`` maps table to column to policy name, only for the
    policies nld manages. ``policies`` maps the lower-case policy name to the
    policy. Every name is lower-case.
    """

    attachments: dict[str, dict[str, str]] = {}
    policies: dict[str, LiveMaskingPolicy] = {}
