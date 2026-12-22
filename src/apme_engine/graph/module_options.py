"""Static parsing of legacy Ansible task module arguments."""

from typing import cast

from apme_engine.graph.types import YAMLDict, YAMLValue

_FILE_MODULES = frozenset({"file", "ansible.builtin.file", "ansible.legacy.file"})


def local_action_options(value: YAMLValue) -> tuple[str, YAMLDict | str] | None:
    """Extract the module and its arguments from ``local_action``.

    Args:
        value: Authored local action in scalar or mapping form.

    Returns:
        The module and its arguments, or None when no module is specified.
    """
    if isinstance(value, str):
        parts = value.split(maxsplit=1)
        if parts:
            return parts[0], parts[1] if len(parts) > 1 else ""
    elif isinstance(value, dict):
        module = value.get("module")
        if isinstance(module, str) and module:
            return module, {key: arg for key, arg in value.items() if key != "module"}
    return None


def parse_file_module_options(module: str, value: YAMLValue) -> YAMLDict | None:
    """Parse legacy scalar arguments for the builtin file module.

    Args:
        module: Authored module name.
        value: Module arguments before normalization.

    Returns:
        Parsed key-value arguments, or None for other inputs.
    """
    if module not in _FILE_MODULES or not isinstance(value, str):
        return None
    from ansible.errors import AnsibleParserError  # noqa: PLC0415
    from ansible.parsing.splitter import parse_kv  # noqa: PLC0415

    try:
        options = cast(YAMLDict, parse_kv(value))
    except (AnsibleParserError, UnicodeError):
        return None
    return options if options and "_raw_params" not in options else None
