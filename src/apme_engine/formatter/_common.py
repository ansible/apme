"""Shared constants and result type for the YAML formatter."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".tox", "htmlcov", ".eggs"}

YAML_EXTENSIONS = {".yml", ".yaml"}

JINJA_NORMALIZE_RE = re.compile(r"\{\{(\s*)(.*?)(\s*)\}\}")

_JINJA_PIPE_RE = re.compile(r"(?<!\|)\|(?!\|)")

_YAML_COMMENT_KEY_RE = re.compile(r"^(?P<indent> *)(?P<key>[^#\s][^:]*):(?:\s|$)")

_BLOCK_SCALAR_HEADER_RE = re.compile(
    r"^(?P<indent> *)(?:.*?:\s*|-\s+)"
    r"(?:(?:&[^\s]+|![^\s]+)\s+)*"
    r"(?P<style>[>|])(?P<modifiers>(?:[+-]?\d?|\d?[+-]?))(?:\s+#.*)?$",
)

_SEQUENCE_MAPPING_HEADER_RE = re.compile(r"^-\s+.+?:")

TASK_KEY_ORDER = [
    "name",
    "when",
    "changed_when",
    "failed_when",
    "loop",
    "loop_control",
    "with_items",
    "with_dict",
    "with_fileglob",
    "with_subelements",
    "with_sequence",
    "with_nested",
    "with_first_found",
    "register",
    "notify",
    "listen",
    "become",
    "become_user",
    "become_method",
    "delegate_to",
    "run_once",
    "ignore_errors",
    "ignore_unreachable",
    "no_log",
    "tags",
    "environment",
    "vars",
    "args",
    "block",
    "rescue",
    "always",
]

_TASK_KEY_SET = set(TASK_KEY_ORDER)

_BLOCK_BODY_KEYS = frozenset({"block", "rescue", "always"})

_BARE_JINJA_KEYS = frozenset({"when", "changed_when", "failed_when", "until", "that"})

_BARE_JINJA_LINE_RE = re.compile(r"^(?P<prefix>\s+(?:" + "|".join(_BARE_JINJA_KEYS) + r"):\s+)(?P<value>.+)$")

_FREE_FORM_MODULE_NAMES = frozenset(
    {
        "ansible.builtin.command",
        "ansible.builtin.shell",
        "ansible.builtin.raw",
        "ansible.builtin.script",
        "ansible.legacy.command",
        "ansible.legacy.shell",
        "ansible.legacy.raw",
        "command",
        "shell",
        "raw",
        "script",
    }
)

_FREE_FORM_LINE_RE = re.compile(
    r"^(?P<indent>\s*-?\s*)(?P<module>"
    + "|".join(re.escape(m) for m in sorted(_FREE_FORM_MODULE_NAMES, key=len, reverse=True))
    + r"):\s+(?P<value>.+)$"
)

_TASK_LIST_KEYS = frozenset({"tasks", "pre_tasks", "post_tasks", "handlers", "block", "rescue", "always"})

_TASK_ITEM_RE = re.compile(r"^(\s*)- \S")

_PLAY_KEYS = frozenset({"hosts", "import_playbook"})

_FORMAT_META_KEYS = frozenset(
    {
        "name",
        "when",
        "changed_when",
        "failed_when",
        "register",
        "notify",
        "listen",
        "become",
        "become_user",
        "become_method",
        "become_flags",
        "delegate_to",
        "run_once",
        "connection",
        "ignore_errors",
        "ignore_unreachable",
        "no_log",
        "tags",
        "environment",
        "vars",
        "args",
        "loop",
        "loop_control",
        "with_items",
        "with_dict",
        "with_fileglob",
        "with_subelements",
        "with_sequence",
        "with_nested",
        "with_first_found",
        "block",
        "rescue",
        "always",
        "any_errors_fatal",
        "max_fail_percentage",
        "check_mode",
        "diff",
        "throttle",
        "timeout",
        "retries",
        "delay",
        "until",
        "debugger",
        "module_defaults",
        "collections",
        "local_action",
    }
)

_KV_RE = re.compile(r"(\w+)=")

_COMMAND_MODULES = frozenset(
    {
        "command",
        "shell",
        "raw",
        "script",
        "ansible.builtin.command",
        "ansible.builtin.shell",
        "ansible.builtin.raw",
        "ansible.builtin.script",
        "ansible.legacy.command",
        "ansible.legacy.shell",
        "ansible.legacy.raw",
    }
)

_MIN_ANSIBLE_VERSION_TUPLE = (2, 14, 0)

_MIN_ANSIBLE_VERSION_STR = "2.14.0"


@dataclass
class FormatResult:
    """Result of formatting a YAML file or content string.

    Attributes:
        path: Path to the file (or placeholder for stdin).
        original: Original content before formatting.
        formatted: Content after formatting.
        changed: True if formatting changed the content.
        diff: Unified diff string (empty if unchanged).
        error: When set, formatting was skipped and ``formatted`` is the
            original content (load/dump failure). Callers must not treat
            this as "already formatted."
    """

    path: Path
    original: str
    formatted: str
    changed: bool
    diff: str = field(default="", repr=False)
    error: str | None = None
