from typing import Final

# Not in nld.governance: it imports the flow graph, which would create
# a circular import for the structure, audit and quality modules.
MASKED_VALUE: Final[str] = "***"
SENSITIVE_MARKER: Final[str] = "\U0001f512"
