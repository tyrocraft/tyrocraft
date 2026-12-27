"""What an ``input_mapping`` entry (and a data contract's source) reads.

An entry copies one value (``from``) or gives a fixed one (``value``), whose strings, also in
lists and objects, may contain ``${...}`` paths. ``\\${`` is a literal ``${``.
"""

import json
import re
from typing import Any, Callable, Dict, List, Optional

_TEMPLATE = re.compile(r"\\\$\{|\$\{[^}]*\}?")


class MissingValueError(ValueError):
    """A template reads a path that has no value."""

    def __init__(self, path: str):
        self.path = path
        super().__init__(f"'{path}' has no value")


def _path(template: str) -> str:
    """The path in ``${path}``; an unclosed template as it is, which is no valid path."""
    return template[2:-1] if template.endswith("}") else template


def template_paths(value: Any) -> List[str]:
    """The paths in the templates of a JSON value, in their order."""
    if isinstance(value, str):
        return [_path(t) for t in _TEMPLATE.findall(value) if t.startswith("$")]
    if isinstance(value, (dict, list)):
        items = value.values() if isinstance(value, dict) else value
        return [path for item in items for path in template_paths(item)]
    return []


def _map_strings(value: Any, change: Callable[[str], Any]) -> Any:
    """A JSON value with each of its strings changed (not the keys of its objects)."""
    if isinstance(value, dict):
        return {key: _map_strings(item, change) for key, item in value.items()}
    if isinstance(value, list):
        return [_map_strings(item, change) for item in value]
    return change(value) if isinstance(value, str) else value


def replace_templates(value: Any, replace: Callable[[str], Any]) -> Any:
    """A JSON value with each template replaced by ``replace(path)``.

    A string that is only one template becomes what it is replaced by; in a text, strings are
    inserted as they are and anything else as JSON (``1.5``, ``true``, ``[1, 2]``).
    """

    def insert(match: "re.Match[str]") -> str:
        if match[0].startswith("\\"):
            return "${"
        found = replace(_path(match[0]))
        return found if isinstance(found, str) else json.dumps(found, ensure_ascii=False)

    def change(text: str) -> Any:
        if text.startswith("$") and _TEMPLATE.fullmatch(text):
            return replace(_path(text))
        return _TEMPLATE.sub(insert, text)

    return _map_strings(value, change)


def mapping_paths(entry: Dict[str, Any]) -> List[str]:
    """Every path an entry reads."""
    if "value" in entry:
        return template_paths(entry["value"])
    source = str(entry.get("from") or "")
    return [source.removeprefix("${").removesuffix("}")] if source else []


def copied_path(entry: Dict[str, Any]) -> Optional[str]:
    """The path whose value an entry passes on as it is (None: a fixed value, a text around
    a value or a ``transform``)."""
    paths = mapping_paths(entry)
    if entry.get("transform") or len(paths) != 1:
        return None
    return paths[0] if entry.get("value", f"${{{paths[0]}}}") == f"${{{paths[0]}}}" else None


def redirect(entry: Dict[str, Any], paths: Dict[str, str]) -> None:
    """Replace ``paths`` (old to new) where an entry reads them, in place."""

    def rewrite(match: "re.Match[str]") -> str:
        path = _path(match[0])
        return f"${{{paths[path]}}}" if path in paths else match[0]

    if "value" in entry:
        entry["value"] = _map_strings(entry["value"], lambda text: _TEMPLATE.sub(rewrite, text))
    else:
        entry["from"] = paths.get(entry["from"], entry["from"])
