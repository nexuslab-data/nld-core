import re
from collections.abc import Iterable


def split_camel_case_string(input_str: str) -> list[str]:
    return re.findall(r"(?:[A-Z]{2,}(?=[A-Z][a-z]|$))|(?:[A-Z][a-z]+)", input_str)


def un_camel(input_str: str) -> str:
    return " ".join(split_camel_case_string(input_str))


def camel_to_snake(name: str) -> str:
    snake_str = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    snake_str = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", snake_str)
    return snake_str.lower()


def camel_to_kebab(name: str) -> str:
    kebab_str = re.sub(r"(.)([A-Z][a-z]+)", r"\1-\2", name)
    kebab_str = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", kebab_str)
    return kebab_str.lower()


def escape_html_entities(text: str) -> str:
    """Escape the three characters HTML and Slack's mrkdwn both reserve."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def truncate_text(
    text: str,
    limit: int,
) -> str:
    """Cut ``text`` to ``limit`` characters, ending with an ellipsis when cut."""
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def split_comma_separated_values(values: Iterable[str]) -> list[str]:
    """Split comma-separated values into unique, stripped, non-empty items.

    Example:
        ``split_comma_separated_values(["a, b", "c,a"])`` returns
        ``["a", "b", "c"]``, in first-seen order.
    """
    items = (item.strip() for value in values for item in value.split(","))
    return list(dict.fromkeys(item for item in items if item))


def mask_values(
    text: str,
    values: Iterable[str],
    mask: str = "***",
) -> str:
    """Replace every occurrence of each value in ``text`` with ``mask``.

    Longer values are masked first, so a value that contains another one is
    hidden whole. Empty values are ignored.

    Example:
        ``mask_values("post to /bot123:abc/send", ["123:abc"])`` returns
        ``"post to /bot***/send"``.
    """
    for value in sorted(
        {value for value in values if value},
        key=len,
        reverse=True,
    ):
        text = text.replace(
            value,
            mask,
        )
    return text
