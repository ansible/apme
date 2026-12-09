"""Read-only Molecule file checks for legacy and native configuration, 24.9.0+.

All inputs come from the uploaded snapshot. This module never imports Molecule,
executes project code, reads host configuration, or resolves network schemas.

This is neutral static analysis, not a validator: it imports only
``apme_engine.graph.types`` so it can be shared by the Native file rules
(L115-L119) and by Ansible ``L057`` scenario discovery without a
validator-to-validator dependency (ADR-076).
"""

from __future__ import annotations

import copy
import json
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from keyword import iskeyword
from pathlib import Path, PurePosixPath
from typing import cast

import yaml
from jsonschema import Draft7Validator
from jsonschema.exceptions import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from apme_engine.graph.types import RuleMetadata, RuleScope, Severity, ViolationDict, YAMLDict, YAMLValue

PROFILE_VERSION = "24.9.0"
NATIVE_PROFILE_VERSION = "26.11.0"
_ASSETS = Path(__file__).parent / "data"
_VIRTUAL_ROOT = "/__apme_project__"
_RUNTIME_ROOT = "/__apme_molecule_runtime__"
_RUNTIME_PATHS = {
    "MOLECULE_EPHEMERAL_DIRECTORY": "",
    "MOLECULE_FILE": "molecule.yml",
    "MOLECULE_STATE_FILE": "state.yml",
    "MOLECULE_INVENTORY_FILE": "inventory/ansible_inventory.yml",
    "MOLECULE_INSTANCE_CONFIG": "instance_config.yml",
}
_ENV = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)(?:(:-|-)([^{}]*))?\}|([A-Za-z_][A-Za-z0-9_]*))")
_EXPANSION_TOKEN = re.compile(r"\$\$|" + _ENV.pattern)
_ACTIONS = frozenset(
    {
        "check",
        "cleanup",
        "converge",
        "create",
        "dependency",
        "destroy",
        "idempotence",
        "prepare",
        "side_effect",
        "syntax",
        "test",
        "verify",
    }
)
_STAGES = frozenset({"cleanup", "create", "converge", "destroy", "prepare", "side_effect", "verify"})
# Repeated protobuf strings do not retain Python's shared-string identity.
# Leave headroom below the validator's 50 MiB message limit for graph findings,
# metadata, and diagnostics. Charge escaped JSON as well as UTF-8 wire content.
_MAX_DIAGNOSTIC_BYTES = 32 * 1024 * 1024
_MAX_SOURCE_BYTES = 4 * 1024 * 1024
_MAX_YAML_NODES = 50_000
_MAX_YAML_DEPTH = 128
_MAX_EXPANSION_ANCHORS = 8192
_MAX_REQUEST_BYTES = 32 * 1024 * 1024
_MAX_REQUEST_NODES = 500_000
_MAX_REQUEST_STEPS = 100_000
_DIAGNOSTIC_OVERHEAD_BYTES = 1024
_INCLUDE_ACTIONS = frozenset(
    prefix + action
    for prefix in ("", "ansible.builtin.", "ansible.legacy.")
    for action in ("include_role", "include_tasks")
)
_TEMPLATE_MARKERS = ("{{", "{%", "{#")
_NAMES = {
    "L115": "Molecule configuration does not match the supported profile",
    "L116": "Molecule file reference is unavailable in the scan",
    "L117": "Molecule scenario sequence contains an invalid action",
    "L118": "Molecule validation needs additional context",
    "L119": "Molecule scenario playbook has invalid YAML or play structure",
}
MOLECULE_RULES = tuple(
    RuleMetadata(
        rule_id=rule_id,
        name=f"Molecule{rule_id}",
        description=description,
        version="v0.0.1",
        severity=Severity.MEDIUM,
        tags=("quality", "molecule"),
        scope=RuleScope.COLLECTION,
    )
    for rule_id, description in _NAMES.items()
)

YamlPath = tuple[str | int, ...]


class _NeedsContext(ValueError):
    """Configuration structure depends on an unresolved substitution."""


class MoleculeAssessmentLimitError(RuntimeError):
    """The whole request cannot be assessed within safe work or output limits."""


class _MoleculeFileLimitError(ValueError):
    """A single source exceeds the limits for safe static assessment."""


class _ConfigYamlError(ValueError):
    """Substituted configuration is not valid YAML.

    Expansion rewrites offsets, so the source line of the problem is computed
    while the expansion map is still available.
    """

    def __init__(self, line: int) -> None:
        """Record where the parse problem is in the uploaded source.

        Args:
            line: One-based line in the original, unexpanded source.
        """
        super().__init__("Molecule config must contain valid YAML with unique keys and mapping structure")
        self.line: int = line


@dataclass(frozen=True)
class _Anchor:
    """One copied or substituted run of expanded configuration text.

    Attributes:
        expanded: Character offset where the run starts in expanded text.
        source: Character offset the run corresponds to in the original source.
        length: Character length of the run in expanded text.
        copied: Whether the run was copied verbatim from the source.
    """

    expanded: int
    source: int
    length: int
    copied: bool


@dataclass(frozen=True)
class _Expanded:
    """Expanded configuration text with a map back to the original source.

    Attributes:
        source: Original, unexpanded config text.
        text: Partially expanded source with unknown variables intact.
        anchors: Runs in expansion order; empty when the map was dropped.
    """

    source: str
    text: str
    anchors: tuple[_Anchor, ...]

    def source_line(self, expanded_offset: int) -> int | None:
        """Return the original source line of an expanded character offset.

        Args:
            expanded_offset: Character offset in the expanded text.

        Returns:
            One-based line in the original source, or None when unknown.
        """
        located: _Anchor | None = None
        for anchor in self.anchors:
            if anchor.expanded > expanded_offset:
                break
            located = anchor
        if located is None:
            return None
        source_offset = located.source
        if located.copied:
            source_offset += min(expanded_offset - located.expanded, located.length)
        return self.source.count("\n", 0, min(source_offset, len(self.source))) + 1


@dataclass
class _WorkBudget:
    """Request-wide limits on untrusted parsing and context traversal.

    Attributes:
        bytes_left: Remaining source and expansion bytes.
        nodes_left: Remaining YAML composition nodes.
        steps_left: Remaining traversal and assessment steps.
    """

    bytes_left: int = _MAX_REQUEST_BYTES
    nodes_left: int = _MAX_REQUEST_NODES
    steps_left: int = _MAX_REQUEST_STEPS

    def charge(self, *, size: int = 0, nodes: int = 0, steps: int = 0) -> None:
        self.bytes_left -= size
        self.nodes_left -= nodes
        self.steps_left -= steps
        if min(self.bytes_left, self.nodes_left, self.steps_left) < 0:
            raise MoleculeAssessmentLimitError(
                "Molecule assessment exceeds request work limits; assessment is incomplete"
            )


class _BoundedLoader(yaml.SafeLoader):
    """Enforce limits while composing, before allocating the complete tree."""

    def __init__(self, source: str, budget: _WorkBudget) -> None:
        """Initialize the composer with a shared request budget.

        Args:
            source: YAML source to compose.
            budget: Remaining request-wide work allowance.
        """
        super().__init__(source)
        self.budget = budget
        self.nodes = 0
        self.depth = 0

    def compose_node(self, parent: yaml.Node | None, index: object) -> yaml.Node:
        self.nodes += 1
        self.budget.charge(nodes=1)
        if self.nodes > _MAX_YAML_NODES or self.depth >= _MAX_YAML_DEPTH:
            raise _MoleculeFileLimitError("Molecule YAML exceeds composition limits")
        self.depth += 1
        try:
            return cast(yaml.Node, super().compose_node(parent, cast(int, index)))
        finally:
            self.depth -= 1


def _compose(source: str, budget: _WorkBudget) -> yaml.Node | None:
    loader = _BoundedLoader(source, budget)
    try:
        return loader.get_single_node()
    finally:
        loader.dispose()


def _charge_source(content: bytes, budget: _WorkBudget) -> None:
    budget.charge(steps=1)
    if len(content) > _MAX_SOURCE_BYTES:
        raise _MoleculeFileLimitError("Molecule source exceeds size limits")
    budget.charge(size=len(content))


@dataclass(frozen=True)
class _Location:
    """Original source of an effective config value.

    Attributes:
        file: Snapshot-relative source file.
        line: One-based source line.
        path: YAML path in that source file.
    """

    file: str
    line: int = 1
    path: YamlPath = ()


@dataclass
class _Document:
    """Parsed data and source origins for one scenario.

    Attributes:
        data: Effective config mapping.
        origins: Effective paths mapped to their original source.
    """

    data: YAMLDict = field(default_factory=dict)
    origins: dict[YamlPath, _Location] = field(default_factory=dict)


@dataclass
class _PlaybookAssessment:
    """Inert playbook structure and import references from one source.

    Attributes:
        findings: Structural diagnostics.
        imports: Source locations and literal, unrendered import values.
        closure_incomplete: Whether imports could not be completely discovered.
    """

    findings: list[ViolationDict] = field(default_factory=list)
    imports: list[tuple[_Location, str]] = field(default_factory=list)
    closure_incomplete: bool = False


PlaybookCache = dict[tuple[str, str], list[ViolationDict]]


@lru_cache(maxsize=2)
def _profile(version: str = PROFILE_VERSION) -> tuple[Draft7Validator, YAMLDict]:
    """Load trusted bundled schema and defaults.

    Args:
        version: Bundled configuration-family profile version.

    Returns:
        Schema validator and immutable-by-convention baseline defaults.
    """
    schema = json.loads((_ASSETS / f"molecule-{version}.json").read_text())
    defaults = cast(YAMLDict, json.loads((_ASSETS / f"defaults-{version}.json").read_text()))
    return Draft7Validator(schema), defaults


@lru_cache(maxsize=2)
def _driver_profile(version: str) -> Draft7Validator:
    """Load the bundled built-in driver schema for a configuration family.

    Args:
        version: Bundled profile version.

    Returns:
        Offline default/delegated driver validator.
    """
    return Draft7Validator(json.loads((_ASSETS / f"driver-{version}.json").read_text()))


def _yaml_path(path: YamlPath) -> str:
    """Format a source path for diagnostics.

    Args:
        path: YAML mapping keys and list offsets.

    Returns:
        A readable JSON-style path.
    """
    return "$" + "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in path)


def _schema_message(version: str, error: ValidationError) -> str:
    """Render a schema violation, preferring the profile's own explanation.

    Upstream schemas annotate selected keywords with ``messages`` entries (for
    example the accepted driver names), which explain what was expected instead
    of naming a jsonschema keyword.

    Args:
        version: Selected profile version.
        error: Violation reported by the bundled profile schema.

    Returns:
        Human-readable, template-free finding message.
    """
    base = f"Configuration violates Molecule {version} schema"
    annotations = error.schema.get("messages") if isinstance(error.schema, dict) else None
    hint = annotations.get(error.validator) if isinstance(annotations, dict) else None
    if isinstance(hint, str) and hint.strip():
        return f"{base}: {hint.strip()}"
    return f"{base} ({error.validator})"


def _finding(rule_id: str, origin: _Location, message: str, severity: str = "medium") -> ViolationDict:
    """Create a normal Native finding without exposing source values.

    Args:
        rule_id: Stable lint rule identifier.
        origin: Source location.
        message: Explanation excluding interpolated secrets.
        severity: Label for this finding; coverage notices covering valid,
            common configuration are advisory (``info``).

    Returns:
        A finding with manual-review scope.
    """
    return {
        "rule_id": rule_id,
        "severity": severity,
        "message": message,
        "file": origin.file,
        "line": origin.line,
        "path": _yaml_path(origin.path),
        "scope": RuleScope.COLLECTION.value,
        "remediation_class": "manual-review",
        "source": "native",
    }


def _source_excerpt(lines: list[str], line: int) -> str:
    """Select original source at a diagnostic for content-based suppression.

    Args:
        lines: Unexpanded source lines, decoded once per source file.
        line: One-based diagnostic line.

    Returns:
        Original line and its indented children, or the document fallback.
    """
    start = max(0, line - 1)
    if start >= len(lines):
        return "\n".join(lines)
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip()) > indent):
        end += 1
    return "\n".join(lines[start:end])


def _diagnostic_string_size(text: str) -> int:
    """Count escaped diagnostic bytes without allocating a large encoding.

    ASCII JSON escaping also bounds the UTF-8 strings copied into protobuf.
    Work is bounded by the output allowance even for a single large source line.

    Args:
        text: Full diagnostic text or original source excerpt.

    Returns:
        Escaped JSON string size including quotes.

    Raises:
        MoleculeAssessmentLimitError: If the string alone exceeds the allowance.
    """
    size = len(text) + 2
    if size > _MAX_DIAGNOSTIC_BYTES:
        raise MoleculeAssessmentLimitError(
            "Molecule diagnostics exceed safe serialization limits; assessment is incomplete"
        )
    size = 2
    for offset in range(0, len(text), 4096):
        size += len(json.encoder.encode_basestring_ascii(text[offset : offset + 4096])) - 2
        if size > _MAX_DIAGNOSTIC_BYTES:
            raise MoleculeAssessmentLimitError(
                "Molecule diagnostics exceed safe serialization limits; assessment is incomplete"
            )
    return size


def _locations(
    node: yaml.Node,
    file: str,
    path: YamlPath = (),
    active: frozenset[int] = frozenset(),
    budget: list[int] | None = None,
    work: _WorkBudget | None = None,
) -> dict[YamlPath, _Location]:
    """Collect source locations and reject recursive or excessively deep YAML.

    Args:
        node: Parsed YAML representation node.
        file: Source path.
        path: Current YAML path.
        active: Ancestor node identities for alias-cycle detection.
        budget: Remaining traversal budget shared across alias expansions.
        work: Optional request-wide work allowance.

    Returns:
        Source location map.

    Raises:
        ValueError: If the YAML is recursive or exceeds the depth limit.
    """
    if budget is None:
        budget = [20_000]
    if work is not None:
        work.charge(steps=1)
    budget[0] -= 1
    if id(node) in active or len(path) > 64 or budget[0] < 0:
        raise ValueError("Recursive or excessively deep YAML")
    result = {path: _Location(file, node.start_mark.line + 1, path)}
    active = active | {id(node)}
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            if isinstance(key, yaml.ScalarNode) and key.value == "<<":
                merged = value.value if isinstance(value, yaml.SequenceNode) else [value]
                for mapping in reversed(merged):
                    result.update(_locations(mapping, file, path, active, budget, work))
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode):
                raise ValueError("Complex YAML keys are not supported")
            if key.value == "<<":
                continue
            child_path = (*path, key.value)
            result.update(_locations(value, file, child_path, active, budget, work))
            result[child_path] = _Location(file, key.start_mark.line + 1, child_path)
    elif isinstance(node, yaml.SequenceNode):
        for index, value in enumerate(node.value):
            result.update(_locations(value, file, (*path, index), active, budget, work))
    return result


def _expand(source: str, variables: Mapping[str, str]) -> _Expanded:
    """Expand known values while preserving unknown context and escaped dollars.

    ``$$`` stays escaped. Collapsing it to ``$`` would make an intentionally
    literal dollar sign indistinguishable from an unresolved reference, so the
    escaped form is kept for the checks that look at values. Size is tracked in
    UTF-8 bytes, so a substitution cannot exceed the byte budget of one source
    by choosing multi-byte characters: an oversized expansion is reported as
    :class:`_MoleculeFileLimitError`.

    Args:
        source: Raw config source.
        variables: Statically known scenario/environment-file values.

    Returns:
        Expanded source and the run map that relocates parse errors back to it.
    """
    pieces: list[str] = []
    anchors: list[_Anchor] = []
    expanded_size = 0
    expanded_length = 0
    position = 0

    def emit(text: str, origin: int, *, copied: bool) -> None:
        nonlocal expanded_size, expanded_length
        if not text:
            return
        expanded_size += len(text.encode("utf-8"))
        if expanded_size > _MAX_SOURCE_BYTES:
            raise _MoleculeFileLimitError("Molecule expansion exceeds size limits")
        previous = anchors[-1] if anchors else None
        if (
            copied
            and previous is not None
            and previous.copied
            and previous.expanded + previous.length == expanded_length
            and previous.source + previous.length == origin
        ):
            anchors[-1] = _Anchor(previous.expanded, previous.source, previous.length + len(text), True)
        elif len(anchors) < _MAX_EXPANSION_ANCHORS:
            anchors.append(_Anchor(expanded_length, origin, len(text), copied))
        else:
            # Pathological substitution counts: drop the map instead of growing
            # it without bound, and let parse errors keep expanded coordinates.
            anchors.clear()
        pieces.append(text)
        expanded_length += len(text)

    for match in _EXPANSION_TOKEN.finditer(source):
        if match.start() > position:
            emit(source[position : match.start()], position, copied=True)
        position = match.start()
        if match.group(0) == "$$":
            emit("$$", position, copied=True)
            position = match.end()
            continue
        name = match.group(1) or match.group(4)
        if name not in variables:
            value = (match.group(3) or "") if match.group(2) else match.group(0)
            if match.group(2) and value.startswith("$"):
                # Molecule resolves a default that is itself a variable reference.
                value = variables.get(value[1:], "")
        else:
            value = variables[name]
            if not value and match.group(2) == ":-":
                value = match.group(3) or ""
                if value.startswith("$"):
                    value = variables.get(value[1:], "")
        emit(value, position, copied=value == match.group(0))
        position = match.end()
    if position < len(source):
        emit(source[position:], position, copied=True)
    return _Expanded(source, "".join(pieces), tuple(anchors))


def _load(file: str, content: bytes, variables: Mapping[str, str], budget: _WorkBudget | None = None) -> _Document:
    """Parse one config with duplicate-key detection and original locations.

    Args:
        file: Snapshot path.
        content: File bytes.
        variables: Known static substitutions.
        budget: Optional shared request-wide work allowance.

    Returns:
        Parsed mapping and its source map.

    Raises:
        ValueError: If config is not a mapping or has an unsafe structure.
        _ConfigYamlError: If substituted content is not valid YAML.
        _NeedsContext: If an unresolved substitution determines the root mapping.
    """
    budget = budget if budget is not None else _WorkBudget()
    _charge_source(content, budget)
    source = content.decode("utf-8")
    expanded = _expand(source, variables)
    budget.charge(size=len(expanded.text.encode("utf-8")))
    try:
        expanded_node = _compose(expanded.text, budget)
    except yaml.YAMLError as error:
        masked_valid = False
        if _ENV.search(expanded.text):
            try:
                _compose(_ENV.sub("APME_ENV_VALUE", expanded.text), budget)
            except yaml.YAMLError:
                pass
            else:
                masked_valid = True
        if masked_valid:
            raise _NeedsContext("Configuration structure requires unavailable environment context") from None
        mark = getattr(error, "problem_mark", None)
        line = expanded.source_line(int(mark.index)) if mark is not None else None
        raise _ConfigYamlError(line if line is not None else 1) from None
    if expanded_node is not None:
        _locations(expanded_node, file, work=budget)
    try:
        node = _compose(source, budget)
    except yaml.YAMLError:
        # Interpolation precedes parsing in Molecule; flow-style ${VAR}
        # placeholders can be invalid YAML until expanded. Mask them only
        # for the original line map, never for validation.
        try:
            node = _compose(_ENV.sub("APME_ENV_VALUE", source), budget)
        except yaml.YAMLError:
            node = None
    locations: dict[YamlPath, _Location] = (
        _locations(node, file, work=budget) if node is not None else {(): _Location(file)}
    )
    loader = YAML(typ="safe", pure=True)
    loader.version = (1, 1)
    data: object = loader.load(expanded.text)
    if data is None:
        data = {}
    if isinstance(data, str) and _unknowns(data):
        raise _NeedsContext("Configuration root needs environment context")
    if not isinstance(data, dict) or any(not isinstance(key, str) for key in data):
        raise ValueError("Molecule configuration must be a mapping with string keys")
    return _Document(cast(YAMLDict, data), locations)


def _merge_values(target: YAMLDict, layer: YAMLDict, path: YamlPath, replaced: set[YamlPath]) -> None:
    """Merge values while recording subtrees whose previous origins are obsolete.

    Args:
        target: Effective configuration mapping to update.
        layer: New configuration mapping.
        path: Prefix for this recursive merge.
        replaced: Replaced subtree paths, updated in place.
    """
    for key, value in layer.items():
        current = (*path, key)
        previous = target.get(key)
        if isinstance(previous, dict) and isinstance(value, dict):
            _merge_values(previous, value, current, replaced)
        else:
            target[key] = copy.deepcopy(value)
            replaced.add(current)


def _merge(target: _Document, layer: _Document) -> None:
    """Merge a config layer with one origin traversal per input document.

    Args:
        target: Effective configuration to update.
        layer: New configuration layer, which is not mutated.
    """
    replaced: set[YamlPath] = set()
    _merge_values(target.data, layer.data, (), replaced)
    for old_path in list(target.origins):
        if any(old_path[:depth] in replaced for depth in range(1, len(old_path) + 1)):
            del target.origins[old_path]
    target.origins.update((path, origin) for path, origin in layer.origins.items() if path)


def _origin(document: _Document, path: YamlPath, fallback: str) -> _Location:
    """Locate the nearest supplied source for a defaulted or merged path.

    Args:
        document: Effective config and source map.
        path: Effective YAML path.
        fallback: Scenario file for baseline defaults.

    Returns:
        Best available original location.
    """
    while path:
        if path in document.origins:
            return document.origins[path]
        path = path[:-1]
    return document.origins.get((), _Location(fallback))


def _unknowns(value: YAMLValue, path: YamlPath = ()) -> list[YamlPath]:
    """Find unresolved substitutions without interpreting Jinja or shell syntax.

    Args:
        value: YAML value to inspect.
        path: YAML path of the value.

    Returns:
        Paths whose values require unavailable context.
    """
    if isinstance(value, str):
        escaped = value.replace("$$", "")
        return [path] if _ENV.search(escaped) or any(marker in value for marker in _TEMPLATE_MARKERS) else []
    if isinstance(value, dict):
        result: list[YamlPath] = []
        for key, child in value.items():
            current = (*path, key)
            if _ENV.search(str(key)):
                result.append(current)
            result.extend(_unknowns(child, current))
        return result
    if isinstance(value, list):
        return [item for index, child in enumerate(value) for item in _unknowns(child, (*path, index))]
    return []


def _is_scenario_config(path: str) -> bool:
    """Identify the configuration files Molecule discovers as scenarios.

    Molecule globs ``molecule/*/molecule.yml`` for roles and
    ``extensions/molecule/**/molecule.yml`` for collections. Other
    ``molecule.yml`` files are shared fragments that are only valid once they are
    copied or layered into a scenario directory, so resolving their references
    from their own location reports every scenario-relative path as absent.

    Args:
        path: Snapshot-relative path.

    Returns:
        Whether the path is a discoverable scenario configuration.
    """
    candidate = PurePosixPath(path)
    if candidate.name not in {"molecule.yml", "molecule.yaml"}:
        return False
    parents = candidate.parent.parts
    if any(parents[index] == "extensions" and parents[index + 1] == "molecule" for index in range(len(parents) - 1)):
        return True
    return candidate.parent.parent.name == "molecule"


def _project_root(scenario: str) -> str:
    """Infer a role or collection root from a scenario snapshot path.

    Args:
        scenario: Molecule config file path.

    Returns:
        Project root relative to the snapshot.
    """
    parts = PurePosixPath(scenario).parts
    if "molecule" not in parts:
        return "."
    index = parts.index("molecule")
    if index and parts[index - 1] == "extensions":
        index -= 1
    return str(PurePosixPath(*parts[:index]))


def _reference(base: str, raw: str) -> str | None:
    """Resolve a literal reference within the uploaded snapshot only.

    Args:
        base: Snapshot-relative scenario or project directory.
        raw: Known literal or virtual-root path.

    Returns:
        Normalized snapshot-relative path, or None for external/dynamic paths.
    """
    if _ENV.search(raw.replace("$$", "")) or any(marker in raw for marker in _TEMPLATE_MARKERS):
        return None
    raw = raw.replace("$$", "$")
    if raw.startswith(_VIRTUAL_ROOT + "/"):
        raw = raw[len(_VIRTUAL_ROOT) + 1 :]
        base = "."
    elif raw.startswith(("/", "~")) or "://" in raw:
        return None
    resolved = posixpath.normpath(posixpath.join(base, raw))
    return None if resolved == ".." or resolved.startswith("../") else resolved


def _mapping_items(node: yaml.MappingNode) -> dict[str, tuple[yaml.ScalarNode, yaml.Node]]:
    """Read effective mapping entries after the caller checks YAML limits.

    Args:
        node: Mapping already assessed for recursion and traversal limits.

    Returns:
        Effective scalar keys and source nodes, including safe YAML merges.
    """
    entries: dict[str, tuple[yaml.ScalarNode, yaml.Node]] = {}
    for key, value in node.value:
        if isinstance(key, yaml.ScalarNode) and key.value == "<<":
            merged = value.value if isinstance(value, yaml.SequenceNode) else [value]
            for mapping in reversed(merged):
                if isinstance(mapping, yaml.MappingNode):
                    entries.update(_mapping_items(mapping))
    entries.update(
        (key.value, (key, value)) for key, value in node.value if isinstance(key, yaml.ScalarNode) and key.value != "<<"
    )
    return entries


@dataclass
class _CollectionLookup:
    """Request-local collection lookup using only uploaded paths and metadata.

    Attributes:
        files: Uploaded snapshot, including collection metadata.
        budget: Shared request-wide work allowance.
        directories: Directory membership index built once from uploaded paths.
        identities: Cached source-project identities, including failed parses.
        parsed_playbooks: Context-independent playbook assessments by path.
        closure_incomplete: Whether scenario import discovery is incomplete.
        closure_truncated: Whether discovery stopped before the reachable
            playbook set was known (unparsable playbook or configuration,
            exhausted depth, or unavailable imported content).
    """

    files: Mapping[str, bytes]
    budget: _WorkBudget = field(default_factory=_WorkBudget)
    directories: set[str] = field(init=False)
    identities: dict[str, tuple[str, str] | None] = field(default_factory=dict, init=False)
    parsed_playbooks: dict[str, _PlaybookAssessment] = field(default_factory=dict, init=False)
    closure_incomplete: bool = field(default=False, init=False)
    closure_truncated: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        """Index uploaded parent paths without reading a filesystem."""
        self.directories = {str(parent) for name in self.files for parent in PurePosixPath(name).parents}

    def _identity(self, project: str) -> tuple[str, str] | None:
        """Read a source collection identity once, caching unavailable metadata.

        Args:
            project: Uploaded project root.

        Returns:
            Declared namespace/name pair, if available.
        """
        if project in self.identities:
            return self.identities[project]
        self.identities[project] = None
        for name in ("galaxy.yml", "MANIFEST.json"):
            metadata_file = str(PurePosixPath(project, name))
            if metadata_file not in self.files:
                continue
            try:
                if name == "galaxy.yml":
                    metadata: object = _load(metadata_file, self.files[metadata_file], {}, self.budget).data
                else:
                    _charge_source(self.files[metadata_file], self.budget)
                    manifest = json.loads(self.files[metadata_file])
                    metadata = manifest.get("collection_info") if isinstance(manifest, dict) else None
                if isinstance(metadata, dict):
                    namespace, collection = metadata.get("namespace"), metadata.get("name")
                    if isinstance(namespace, str) and isinstance(collection, str):
                        self.identities[project] = (namespace, collection)
                        break
            except (YAMLError, yaml.YAMLError, UnicodeError, ValueError, RecursionError):
                continue
        return self.identities[project]

    def resolve(self, value: str, scenario: str) -> tuple[bool, str | None]:
        """Resolve a qualified import inside the first available collection copy.

        Args:
            value: Literal import reference, possibly with a YAML extension.
            scenario: Scenario supplying the project root.

        Returns:
            Whether this is collection syntax and an available playbook path.
        """
        extension = next((suffix for suffix in (".yml", ".yaml") if value.endswith(suffix)), "")
        stem = value.removesuffix(extension) if extension else value
        match = re.fullmatch(r"(\w+)\.(\w+)\.(\w+(?:\.\w+)*)", stem)
        if match is None:
            return False, None
        namespace, collection, resource = match.groups()
        if any(not part.isidentifier() or iskeyword(part) for part in (namespace, collection)):
            return False, None
        project = _project_root(scenario)
        roots = [
            str(PurePosixPath(project, "collections/ansible_collections", namespace, collection)),
            str(PurePosixPath(project, "ansible_collections", namespace, collection)),
        ]
        parts = PurePosixPath(project).parts
        if "ansible_collections" in parts:
            index = parts.index("ansible_collections")
            roots.append(str(PurePosixPath(*parts[: index + 1], namespace, collection)))
        if self._identity(project) == (namespace, collection):
            roots.append(project)
        root = next((candidate for candidate in roots if candidate in self.directories), None)
        if root is None:
            return True, None
        target = str(PurePosixPath(root, "playbooks", resource.replace(".", "/") + extension))
        for candidate in (target,) if extension else (target, target + ".yml", target + ".yaml"):
            if candidate in self.files:
                return True, candidate
        return True, None


def _playbook_defaults(node: yaml.SequenceNode, file: str) -> list[ViolationDict]:
    """Check defaults and task-section shapes in executable playbook scopes.

    Args:
        node: Play list already checked for safe YAML traversal bounds.
        file: Snapshot-relative source file.

    Returns:
        L119 findings for malformed defaults or sections, without resolving plugins.
    """
    findings: list[ViolationDict] = []
    pending: list[tuple[yaml.Node, YamlPath]] = [(play, (index,)) for index, play in enumerate(node.value)]
    while pending:
        scope, path = pending.pop()
        if not isinstance(scope, yaml.MappingNode):
            if len(path) > 1 and path[-2] in {
                "pre_tasks",
                "tasks",
                "post_tasks",
                "handlers",
                "block",
                "rescue",
                "always",
            }:
                findings.append(
                    _finding(
                        "L119",
                        _Location(file, scope.start_mark.line + 1, path),
                        "Scenario task entry must be a mapping",
                    )
                )
            continue
        entries = _mapping_items(scope)
        defaults_entry = entries.get("module_defaults")
        if defaults_entry is not None:
            key, value = defaults_entry
            if value.tag != "tag:yaml.org,2002:null":
                layers = value.value if isinstance(value, yaml.SequenceNode) else [value]
                valid = True
                for layer in layers:
                    if not isinstance(layer, yaml.MappingNode):
                        valid = False
                        break
                    for name, parameters in _mapping_items(layer).values():
                        if (
                            not isinstance(name, yaml.ScalarNode)
                            or name.tag != "tag:yaml.org,2002:str"
                            or not name.value
                            or any(marker in name.value for marker in _TEMPLATE_MARKERS)
                            or not (
                                (
                                    isinstance(parameters, yaml.MappingNode)
                                    and all(
                                        parameter.tag == "tag:yaml.org,2002:str"
                                        for parameter, _ in _mapping_items(parameters).values()
                                    )
                                )
                                or (
                                    isinstance(parameters, yaml.ScalarNode)
                                    and any(marker in parameters.value for marker in _TEMPLATE_MARKERS)
                                )
                            )
                        ):
                            valid = False
                            break
                if not valid:
                    findings.append(
                        _finding(
                            "L119",
                            _Location(file, key.start_mark.line + 1, (*path, "module_defaults")),
                            "Invalid module_defaults: expected static module/group names with parameter mappings",
                        )
                    )
        if len(path) == 3 and path[1] == "roles":
            # Other role-declaration keys may be role parameters, not task scopes.
            continue
        if len(path) == 1:
            roles = entries.get("roles")
            if roles is not None and isinstance(roles[1], yaml.SequenceNode):
                pending.extend((role, (*path, "roles", index)) for index, role in enumerate(roles[1].value))
        for section in ("pre_tasks", "tasks", "post_tasks", "handlers", "block", "rescue", "always"):
            section_entry = entries.get(section)
            if section_entry is None:
                continue
            section_key, section_value = section_entry
            if isinstance(section_value, yaml.SequenceNode):
                pending.extend((task, (*path, section, index)) for index, task in enumerate(section_value.value))
            elif (
                len(path) == 1
                and section in {"pre_tasks", "tasks", "post_tasks", "handlers"}
                and section_value.tag == "tag:yaml.org,2002:null"
            ):
                # Plays use load_list_of_blocks, which accepts None; nested block
                # sections use load_list_of_tasks and require an actual list.
                continue
            else:
                findings.append(
                    _finding(
                        "L119",
                        _Location(file, section_key.start_mark.line + 1, (*path, section)),
                        f"Scenario task section '{section}' must be a list",
                    )
                )
        invocations = [(entries[action][1], (*path, action), False) for action in _INCLUDE_ACTIONS if action in entries]
        for form in ("action", "local_action"):
            if form not in entries:
                continue
            value = entries[form][1]
            if isinstance(value, yaml.MappingNode):
                module = _mapping_items(value).get("module")
                if (
                    module is not None
                    and isinstance(module[1], yaml.ScalarNode)
                    and module[1].value.split(maxsplit=1)[:1]
                    and module[1].value.split(maxsplit=1)[0] in _INCLUDE_ACTIONS
                ):
                    invocations.append((value, (*path, form), True))
            elif (
                isinstance(value, yaml.ScalarNode)
                and value.value.split(maxsplit=1)[:1]
                and value.value.split(maxsplit=1)[0] in _INCLUDE_ACTIONS
            ):
                invocations.append((value, (*path, form), True))
        for arguments, origin, old_style in invocations:
            apply_entry = _mapping_items(arguments).get("apply") if isinstance(arguments, yaml.MappingNode) else None
            if old_style and isinstance(arguments, yaml.MappingNode):
                nested = _mapping_items(arguments).get("args")
                if nested is not None and isinstance(nested[1], yaml.MappingNode):
                    nested_apply = _mapping_items(nested[1]).get("apply")
                    if nested_apply is not None:
                        apply_entry = nested_apply
                        origin = (*origin, "args")
            if apply_entry is None:
                task_args = entries.get("args")
                if task_args is not None and isinstance(task_args[1], yaml.MappingNode):
                    apply_entry = _mapping_items(task_args[1]).get("apply")
                    origin = (*path, "args")
            if apply_entry is not None:
                pending.append((apply_entry[1], (*origin, "apply")))
    return findings


def _playbook(file: str, content: bytes, budget: _WorkBudget | None = None) -> _PlaybookAssessment:
    """Inspect scenario YAML structure without evaluating Ansible plugins.

    Args:
        file: Snapshot-relative playbook path.
        content: Playbook bytes.
        budget: Optional shared request-wide work allowance.

    Returns:
        Structural findings and unrendered imports for static reference checks.
    """
    budget = budget if budget is not None else _WorkBudget()
    try:
        _charge_source(content, budget)
        node = _compose(content.decode("utf-8"), budget)
        if node is not None:
            _locations(node, file, work=budget)
        if not isinstance(node, yaml.SequenceNode):
            return _PlaybookAssessment(
                [_finding("L119", _Location(file), "Scenario playbook must be a list of plays")],
                closure_incomplete=True,
            )
        findings = _playbook_defaults(node, file)
        imports: list[tuple[_Location, str]] = []
        closure_incomplete = False
        for index, play in enumerate(node.value):
            entries = _mapping_items(play) if isinstance(play, yaml.MappingNode) else {}
            if not entries.keys() & {
                "hosts",
                "import_playbook",
                "ansible.builtin.import_playbook",
                "ansible.legacy.import_playbook",
            }:
                findings.append(
                    _finding(
                        "L119",
                        _Location(file, play.start_mark.line + 1, (index,)),
                        "Scenario play must define hosts or import_playbook",
                    )
                )
            for key, value in entries.values():
                if isinstance(key, yaml.ScalarNode) and key.value in {
                    "import_playbook",
                    "ansible.builtin.import_playbook",
                    "ansible.legacy.import_playbook",
                }:
                    origin = _Location(file, key.start_mark.line + 1, (index, key.value))
                    if (
                        isinstance(value, yaml.ScalarNode)
                        and (value.tag == "tag:yaml.org,2002:str" or not value.tag.startswith("tag:yaml.org,2002:"))
                        and value.value.strip()
                    ):
                        imports.append((origin, value.value))
                    else:
                        closure_incomplete = True
                        findings.append(
                            _finding("L119", origin, "Scenario play import_playbook must be a non-empty string path")
                        )
        return _PlaybookAssessment(findings, imports, closure_incomplete)
    except (yaml.YAMLError, UnicodeError, ValueError, RecursionError) as error:
        mark = getattr(error, "problem_mark", None)
        return _PlaybookAssessment(
            [
                _finding(
                    "L119",
                    _Location(file, mark.line + 1 if mark is not None else 1),
                    "Scenario playbook contains invalid YAML",
                )
            ],
            closure_incomplete=True,
        )


def _migrate_native(document: _Document) -> None:
    """Apply upstream legacy-to-native precedence while retaining source paths.

    Molecule merges user layers before migration; explicitly supplied legacy
    fields replace their native equivalents. Defaults must be applied later.
    Invalid parent structures are left intact for schema diagnostics.

    Args:
        document: Merged user configuration, before profile defaults.
    """
    provisioner = document.data.get("provisioner")
    if not isinstance(provisioner, dict):
        return
    mappings: dict[str, tuple[str, ...]] = {
        "ansible_args": ("executor", "args", "ansible_playbook"),
        "config_options": ("cfg",),
        "env": ("env",),
        "playbooks": ("playbooks",),
    }
    if not any(key in provisioner for key in mappings):
        return
    native = document.data.setdefault("ansible", {})
    if not isinstance(native, dict):
        return
    for key, destination in mappings.items():
        if key not in provisioner:
            continue
        target = native
        for part in destination[:-1]:
            child = target.setdefault(part, {})
            if not isinstance(child, dict):
                break
            target = child
        else:
            target[destination[-1]] = provisioner.pop(key)
            old_path: YamlPath = ("provisioner", key)
            new_path: YamlPath = ("ansible", *destination)
            source_origins = {
                new_path + path[len(old_path) :]: origin
                for path, origin in document.origins.items()
                if path[: len(old_path)] == old_path
            }
            for path in list(document.origins):
                if path[: len(new_path)] == new_path or path[: len(old_path)] == old_path:
                    del document.origins[path]
            document.origins.update(source_origins)


def _assess_playbook(
    file: str, cache: PlaybookCache, scenario: str, collections: _CollectionLookup, active: frozenset[str] = frozenset()
) -> list[ViolationDict]:
    """Assess each referenced snapshot playbook at most once per request.

    Args:
        file: Snapshot-relative playbook.
        cache: Request-local findings keyed by source and scenario context.
        scenario: Scenario supplying the known Molecule context.
        collections: Request-local snapshot and collection lookup.
        active: Current import chain for cycle and depth limits.

    Returns:
        Cached structural findings, treated as immutable by callers.
    """
    collections.budget.charge(steps=1)
    if file in active:
        return [_finding("L119", _Location(file), "Scenario playbook imports form a cycle")]
    if len(active) > 64:
        collections.closure_incomplete = True
        collections.closure_truncated = True
        return [_finding("L118", _Location(file), "Playbook import depth exceeds the static assessment limit")]
    key = (file, scenario)
    if key not in cache:
        files = collections.files
        if file not in collections.parsed_playbooks:
            collections.parsed_playbooks[file] = _playbook(file, files[file], collections.budget)
        assessment = collections.parsed_playbooks[file]
        cache[key] = list(assessment.findings)
        if assessment.closure_incomplete:
            collections.closure_incomplete = True
            collections.closure_truncated = True
        directories = {
            "project": posixpath.normpath(f"{_VIRTUAL_ROOT}/{_project_root(scenario)}"),
            "scenario": posixpath.normpath(f"{_VIRTUAL_ROOT}/{PurePosixPath(scenario).parent}"),
        }
        for origin, value in assessment.imports:
            collections.budget.charge(steps=1)
            value = re.sub(
                r"{{\s*molecule_(project|scenario)_directory\s*}}",
                lambda match: directories[match.group(1)],
                value,
            )
            reference = _reference(str(PurePosixPath(file).parent), value)
            is_collection, collection_reference = collections.resolve(value, scenario)
            if collection_reference is not None:
                reference = collection_reference
            elif is_collection and reference not in files:
                collections.closure_incomplete = True
                collections.closure_truncated = True
                cache[key].append(
                    _finding(
                        "L118",
                        origin,
                        "Collection playbook content is unavailable in the supplied scan; "
                        "collection resolution was not assessed",
                    )
                )
                continue
            if reference is None:
                collections.closure_incomplete = True
                collections.closure_truncated = True
                cache[key].append(
                    _finding(
                        "L118", origin, "Playbook import needs unavailable context; expressions were not evaluated"
                    )
                )
            elif reference not in files:
                cache[key].append(_finding("L116", origin, "Imported playbook is absent from the supplied scan"))
            else:
                # Keep each file's findings once in the request cache. Copying
                # transitive findings into each parent expands import DAGs.
                if reference in active | {file}:
                    cache[key].append(_finding("L119", origin, "Scenario playbook imports form a cycle"))
                elif len(active) >= 64:
                    collections.closure_incomplete = True
                    collections.closure_truncated = True
                    cache[(reference, scenario)] = [
                        _finding("L118", origin, "Playbook import depth exceeds the static assessment limit")
                    ]
                else:
                    _assess_playbook(reference, cache, scenario, collections, active | {file})
    return cache[key]


def _references(
    document: _Document, scenario: str, files: Mapping[str, bytes], cache: PlaybookCache, collections: _CollectionLookup
) -> list[ViolationDict]:
    """Check configured playbooks, inventory links, and Galaxy requirement files.

    Args:
        document: Effective scenario config.
        scenario: Molecule config path.
        files: Complete supplied snapshot, including non-YAML artifacts.
        cache: Request-local playbook assessment cache.
        collections: Request-local collection lookup.

    Returns:
        Reference, context, and playbook findings.
    """
    provisioner = document.data.get("provisioner")
    native = "ansible" in document.data
    section = "ansible" if native else "provisioner"
    ansible = document.data.get(section)
    paths: list[tuple[YamlPath, YAMLValue, bool]] = []
    findings: list[ViolationDict] = []
    dependency = document.data.get("dependency")
    if isinstance(dependency, dict) and dependency.get("name") == "galaxy" and dependency.get("enabled") is not False:
        options = dependency.get("options")
        if isinstance(options, dict):
            paths.extend(
                (("dependency", "options", key), options[key], False)
                for key in ("role-file", "requirements-file")
                if key in options
            )
    playbooks = ansible.get("playbooks") if isinstance(ansible, dict) else None
    if isinstance(playbooks, dict):
        driver = document.data.get("driver")
        driver_name = driver.get("name") if isinstance(driver, dict) else "default"
        selected = playbooks.get(driver_name) if isinstance(driver_name, str) else None
        for stage, value in playbooks.items():
            if _unknowns(str(stage)):
                continue
            path: YamlPath = (section, "playbooks", stage)
            if isinstance(value, dict):
                if not native and stage == driver_name:
                    paths.extend(((*path, name), item, True) for name, item in value.items() if name in _STAGES)
                elif native or stage in _STAGES:
                    paths.append((path, value, True))
            elif stage in _STAGES:
                if not isinstance(selected, dict) or stage not in selected:
                    paths.append((path, value, True))
            elif path in document.origins and not _unknowns(str(stage)):
                findings.append(_finding("L115", _origin(document, path, scenario), "Unknown Molecule playbook stage"))
    inventory = provisioner.get("inventory") if isinstance(provisioner, dict) else None
    if isinstance(inventory, dict) and isinstance(inventory.get("links"), dict):
        links = cast(YAMLDict, inventory["links"])
        paths.extend((("provisioner", "inventory", "links", key), value, False) for key, value in links.items())
    checked: set[str] = set()
    for path, value, is_playbook in paths:
        collections.budget.charge(steps=1)
        verifier = document.data.get("verifier")
        if (
            path[-1] == "verify"
            and isinstance(verifier, dict)
            and (verifier.get("name") != "ansible" or verifier.get("enabled") is False)
        ):
            if verifier.get("enabled") is not False and _unknowns(verifier.get("name")):
                collections.closure_incomplete = True
            continue
        explicit = path in document.origins
        if value is None:
            continue
        origin = _origin(document, path, scenario)
        if not isinstance(value, str) or not value.strip():
            if is_playbook:
                collections.closure_incomplete = True
            if explicit:
                findings.append(
                    _finding("L116", origin, "Configured file reference must be a non-empty string or null")
                )
            continue
        base = _project_root(scenario) if path[0] == "dependency" else str(PurePosixPath(scenario).parent)
        reference = _reference(base, value)
        if reference is None:
            if is_playbook:
                collections.closure_incomplete = True
            if explicit and not _unknowns(value):
                findings.append(
                    _finding("L118", origin, "Configured reference cannot be resolved within the supplied snapshot")
                )
            continue
        if reference not in files and reference.endswith("/converge.yml"):
            fallback = reference.removesuffix("converge.yml") + "playbook.yml"
            if fallback in files:
                reference = fallback
        present = reference in files or (not is_playbook and reference.rstrip("/") in collections.directories)
        if not present:
            if explicit:
                message = "Configured reference is absent from the supplied scan; it may be missing or excluded"
                if is_playbook:
                    message += f" (scenario: {scenario})"
                    if path[-1] != "converge":
                        message += "; Molecule may skip this optional stage"
                findings.append(
                    _finding(
                        "L116",
                        origin,
                        message,
                    )
                )
            continue
        if is_playbook and reference in files and reference not in checked:
            checked.add(reference)
            findings.extend(_assess_playbook(reference, cache, scenario, collections))
    return findings


def _sequences(
    document: _Document, scenario: str, files: Mapping[str, bytes], cache: PlaybookCache, collections: _CollectionLookup
) -> list[ViolationDict]:
    """Validate action names and references for supported action arguments.

    Args:
        document: Effective scenario.
        scenario: Config file path.
        files: Supplied snapshot.
        cache: Request-local playbook assessment cache.
        collections: Request-local collection lookup.

    Returns:
        Invalid-action and action-reference findings.
    """
    config = document.data.get("scenario")
    if not isinstance(config, dict):
        return []
    findings: list[ViolationDict] = []
    for key, sequence in config.items():
        if not isinstance(key, str) or not key.endswith("_sequence") or not isinstance(sequence, list):
            continue
        for index, value in enumerate(sequence):
            collections.budget.charge(steps=1)
            path = ("scenario", key, index)
            origin = _origin(document, path, scenario)
            if not isinstance(value, str) or _unknowns(value):
                continue
            action, *arguments = value.split(" ")
            if action not in _ACTIONS:
                findings.append(
                    _finding(
                        "L117",
                        origin,
                        "Unknown Molecule action; use a supported lifecycle action",
                    )
                )
                continue
            if action not in {"side_effect", "verify"}:
                if any(arguments):
                    findings.append(_finding("L117", origin, "Playbook arguments are ignored by this lifecycle action"))
                continue
            verifier = document.data.get("verifier")
            if (
                action == "verify"
                and isinstance(verifier, dict)
                and (verifier.get("name") != "ansible" or verifier.get("enabled") is False)
            ):
                if verifier.get("enabled") is not False:
                    if _unknowns(verifier.get("name")):
                        collections.closure_incomplete = True
                    findings.append(
                        _finding(
                            "L118",
                            origin,
                            "Non-Ansible verifier code was not assessed as Ansible playbooks",
                            severity="info",
                        )
                    )
                continue
            for argument in arguments:
                if not argument:
                    continue
                reference = _reference(str(PurePosixPath(scenario).parent), argument)
                if reference is None:
                    collections.closure_incomplete = True
                    findings.append(_finding("L118", origin, "Action argument requires unavailable path context"))
                elif reference not in files:
                    findings.append(
                        _finding("L116", origin, "Action playbook reference is absent from the supplied scan")
                    )
                else:
                    findings.extend(_assess_playbook(reference, cache, scenario, collections))
    return findings


def _normalised_files(files: Mapping[str, bytes]) -> dict[str, bytes]:
    """Map snapshot paths to the single spelling discovery uses.

    Uploads are normally normalised already, but library callers build their own
    mappings. Accepting ``./`` prefixes, duplicated separators, and trailing
    slashes keeps shared configuration and scenario discovery stable instead of
    silently treating a present file as missing.

    Args:
        files: Snapshot paths mapped to bytes, in any equivalent spelling.

    Returns:
        Snapshot mapping keyed by normalised relative POSIX paths.
    """
    normalised: dict[str, bytes] = {}
    for path, content in files.items():
        candidate = str(path).replace("\\", "/")
        if not candidate.startswith("/"):
            candidate = posixpath.normpath(candidate)
            if candidate in ("", "."):
                continue
        if not _usable_snapshot_path(candidate):
            continue
        normalised.setdefault(candidate, content)
    return normalised


def _usable_snapshot_path(path: str) -> bool:
    """Reject supplied paths that can never name uploaded source.

    Uploads are normalised before they reach this module, so an absolute,
    parent-relative, or NUL-bearing key can only come from a direct caller.
    Dropping such keys keeps them out of findings, which are later reused as
    source locations and suppression keys.

    Args:
        path: Normalised POSIX-style snapshot path.

    Returns:
        True when the path is a plain relative path inside the snapshot.
    """
    if not path or path.startswith("/") or "\x00" in path:
        return False
    return ".." not in PurePosixPath(path).parts


def _molecule_assessment(
    files: Mapping[str, bytes],
) -> tuple[list[ViolationDict], frozenset[str], bool, bool]:
    """Validate all supplied Molecule scenarios without requiring a graph.

    Args:
        files: Uploaded paths mapped to bytes; never server filesystem paths.

    Returns:
        Deterministically ordered file findings, resolved static playbook paths,
        whether discovery is incomplete, and whether it stopped before the
        reachable playbook set was known.
    """
    files = _normalised_files(files)
    scenarios = sorted(file for file in files if _is_scenario_config(file))
    if not scenarios:
        return [], frozenset(), False, False
    findings: list[ViolationDict] = []
    playbook_cache: PlaybookCache = {}
    collections = _CollectionLookup(files)
    for scenario in scenarios:
        collections.budget.charge(steps=1)
        if PurePosixPath(scenario).name != "molecule.yml":
            findings.append(
                _finding(
                    "L118",
                    _Location(scenario),
                    "Molecule discovers scenario configuration as molecule.yml; rename this file so the scenario runs",
                    severity="info",
                )
            )
        root = _project_root(scenario)
        directory = str(PurePosixPath(scenario).parent)
        variables = {
            "MOLECULE_PROJECT_DIRECTORY": posixpath.normpath(f"{_VIRTUAL_ROOT}/{root}"),
            "MOLECULE_SCENARIO_DIRECTORY": posixpath.normpath(f"{_VIRTUAL_ROOT}/{directory}"),
            "MOLECULE_SCENARIO_NAME": PurePosixPath(directory).name,
            **{name: str(PurePosixPath(_RUNTIME_ROOT, suffix)) for name, suffix in _RUNTIME_PATHS.items()},
        }
        environment_values: dict[str, str] = {}
        environment_file = posixpath.normpath(posixpath.join(root, ".env.yml"))
        if environment_file in files:
            try:
                environment = _load(environment_file, files[environment_file], {}, collections.budget)
                environment_values.update(
                    (key, str(value))
                    for key, value in environment.data.items()
                    if isinstance(value, str | int | float | bool)
                )
                variables.update(environment_values)
            except (YAMLError, yaml.YAMLError, UnicodeError, ValueError, RecursionError):
                findings.append(
                    _finding(
                        "L118",
                        _Location(environment_file),
                        "Environment file could not be assessed; substitutions remain unknown",
                    )
                )
        supplied = _Document({}, {(): _Location(scenario)})
        base = posixpath.normpath(posixpath.join(root, ".config/molecule/config.yml"))
        layers = ([base] if base in files else []) + [scenario]
        valid = True
        for file in layers:
            try:
                _merge(supplied, _load(file, files[file], variables, collections.budget))
            except _NeedsContext:
                findings.append(
                    _finding("L118", _Location(file), "Configuration root requires unavailable environment context")
                )
                valid = False
            except (YAMLError, yaml.YAMLError, UnicodeError, ValueError, RecursionError) as error:
                line = getattr(error, "line", None)
                if line is None:
                    mark = getattr(error, "problem_mark", None)
                    line = mark.line + 1 if mark is not None else 1
                findings.append(
                    _finding(
                        "L115",
                        _Location(file, line),
                        "Molecule config must contain valid YAML with unique keys and mapping structure",
                    )
                )
                valid = False
        if not valid:
            collections.closure_incomplete = True
            collections.closure_truncated = True
            continue
        version = NATIVE_PROFILE_VERSION if {"ansible", "shared_state"} & supplied.data.keys() else PROFILE_VERSION
        scenario_config = supplied.data.get("scenario")
        derived_name = PurePosixPath(directory).name
        if version == NATIVE_PROFILE_VERSION and "extensions/molecule/" in directory:
            derived_name = directory.rsplit("extensions/molecule/", 1)[-1] or derived_name
        name = scenario_config.get("name", derived_name) if isinstance(scenario_config, dict) else derived_name
        if (
            "MOLECULE_SCENARIO_NAME" not in environment_values
            and isinstance(name, str)
            and name != variables["MOLECULE_SCENARIO_NAME"]
        ):
            variables["MOLECULE_SCENARIO_NAME"] = name
            supplied = _Document({}, {(): _Location(scenario)})
            try:
                for file in layers:
                    _merge(supplied, _load(file, files[file], variables, collections.budget))
            except _NeedsContext:
                collections.closure_incomplete = True
                collections.closure_truncated = True
                findings.append(
                    _finding("L118", _Location(file), "Configuration root requires unavailable environment context")
                )
                continue
            except (YAMLError, yaml.YAMLError, UnicodeError, ValueError, RecursionError):
                collections.closure_incomplete = True
                collections.closure_truncated = True
                findings.append(
                    _finding(
                        "L115",
                        _Location(file),
                        "Molecule config must contain valid YAML with unique keys and mapping structure",
                    )
                )
                continue
        if version == NATIVE_PROFILE_VERSION:
            _migrate_native(supplied)
        validator, defaults = _profile(version)
        effective = _Document(copy.deepcopy(defaults), {(): _Location(scenario)})
        _merge(effective, supplied)
        unknown = _unknowns(effective.data)
        if any(
            path in {("provisioner",), ("ansible",), ("scenario",), ("driver",)}
            or path[:2] in {("provisioner", "playbooks"), ("ansible", "playbooks"), ("driver", "name")}
            or (len(path) >= 2 and path[0] == "scenario" and str(path[1]).endswith("_sequence"))
            for path in unknown
        ):
            collections.closure_incomplete = True
        for path in unknown:
            findings.append(
                _finding(
                    "L118",
                    _origin(effective, path, scenario),
                    "Value needs environment or template context; dependent checks are incomplete",
                )
            )
        _validate_scenario_schema(effective, version, scenario, unknown, collections, findings, validator)
        findings.extend(_references(effective, scenario, files, playbook_cache, collections))
        findings.extend(_sequences(effective, scenario, files, playbook_cache, collections))
    return _finalize_assessment(findings, files, playbook_cache, collections)


def _finalize_assessment(
    findings: list[ViolationDict],
    files: Mapping[str, bytes],
    playbook_cache: PlaybookCache,
    collections: _CollectionLookup,
) -> tuple[list[ViolationDict], frozenset[str], bool, bool]:
    """Deduplicate findings, enforce size limits, and attach source excerpts.

    Args:
        findings: Violations collected during scenario assessment.
        files: Uploaded paths mapped to bytes.
        playbook_cache: Findings cached per resolved playbook.
        collections: Collection dependency lookup helper.

    Returns:
        Deduplicated findings, resolved playbook paths, and incompleteness flags.

    Raises:
        MoleculeAssessmentLimitError: If complete diagnostics exceed safe
            serialization limits.
    """
    findings.extend(finding for cached in playbook_cache.values() for finding in cached)
    unique = {
        (str(item["rule_id"]), str(item["file"]), str(item["line"]), str(item["path"]), str(item["message"])): item
        for item in findings
    }
    result = [unique[key] for key in sorted(unique)]
    source_lines: dict[str, list[str]] = {}
    excerpts: dict[tuple[str, int], tuple[str, int]] = {}
    remaining = _MAX_DIAGNOSTIC_BYTES
    for finding in result:
        source_file = str(finding["file"])
        if source_file not in source_lines:
            source_lines[source_file] = files.get(source_file, b"").decode("utf-8", errors="replace").splitlines()
        line = int(str(finding.get("line") or 1))
        key = (source_file, line)
        if key not in excerpts:
            excerpt = _source_excerpt(source_lines[source_file], line)
            excerpts[key] = (excerpt, _diagnostic_string_size(excerpt))
        excerpt, excerpt_bytes = excerpts[key]
        # Charge every occurrence, even though Python findings share one string.
        remaining -= _DIAGNOSTIC_OVERHEAD_BYTES + excerpt_bytes
        for value in finding.values():
            if isinstance(value, str):
                remaining -= _diagnostic_string_size(value)
        if remaining < 0:
            raise MoleculeAssessmentLimitError(
                "Molecule diagnostics exceed safe serialization limits; assessment is incomplete"
            )
        finding["original_yaml"] = excerpt
    return (
        result,
        frozenset(file for file, _scenario in playbook_cache),
        collections.closure_incomplete,
        collections.closure_truncated,
    )


def _validate_scenario_schema(
    effective: _Document,
    version: str,
    scenario: str,
    unknown: list[YamlPath],
    collections: _CollectionLookup,
    findings: list[ViolationDict],
    validator: Draft7Validator,
) -> None:
    """Validate the effective scenario config, appending schema findings.

    Args:
        effective: Merged scenario document.
        version: Schema version in use.
        scenario: Scenario name for finding paths.
        unknown: Unrecognized top-level keys encountered during merge.
        collections: Collection dependency lookup helper.
        findings: Violation list to append to.
        validator: Draft 7 validator for the scenario schema.
    """
    validators = [validator]
    driver = effective.data.get("driver")
    if isinstance(driver, dict) and driver.get("name") in ("default", "delegated"):
        validators.append(_driver_profile(version))
    invalid_driver = False
    for schema_error in (error for profile in validators for error in profile.iter_errors(effective.data)):
        collections.budget.charge(steps=1)
        path = tuple(schema_error.absolute_path)
        if path == ("driver", "name"):
            invalid_driver = True
        if any(path[: len(item)] == item for item in unknown):
            continue
        if (
            path[:1] == ("dependency",)
            and ("dependency", "name") in unknown
            and {"then", "else"}.intersection(schema_error.absolute_schema_path)
        ):
            continue
        if (
            schema_error.validator == "additionalProperties"
            and isinstance(schema_error.instance, dict)
            and isinstance(schema_error.schema, dict)
        ):
            allowed = schema_error.schema.get("properties", {})
            for key in schema_error.instance:
                if key not in allowed:
                    key_path = (*path, key)
                    # Only an unresolved key *name* hides the key itself;
                    # an unresolved value is reported separately by L118.
                    if _unknowns(str(key)):
                        continue
                    findings.append(
                        _finding(
                            "L115",
                            _origin(effective, key_path, scenario),
                            f"Configuration key is not supported by the Molecule {version} profile",
                        )
                    )
        else:
            findings.append(
                _finding(
                    "L115",
                    _origin(effective, path, scenario),
                    _schema_message(version, schema_error),
                )
            )
    if (
        isinstance(driver, dict)
        and driver.get("name") not in ("default", "delegated")
        and not _unknowns(driver.get("name"))
        and not invalid_driver
    ):
        findings.append(
            _finding(
                "L118",
                _origin(effective, ("driver", "name"), scenario),
                "Core schema checked; external driver installation and driver-specific schema were not assessed",
                severity="info",
            )
        )


def validate_molecule(files: Mapping[str, bytes]) -> list[ViolationDict]:
    """Validate supplied Molecule scenarios using only uploaded bytes.

    Oversized diagnostics propagate ``MoleculeAssessmentLimitError`` rather
    than returning partial findings or truncated suppression source.

    Args:
        files: Uploaded snapshot paths mapped to bytes.

    Returns:
        Deterministically ordered Native file findings.

    """
    return _molecule_assessment(files)[0]


def molecule_playbook_paths(files: Mapping[str, bytes]) -> frozenset[str]:
    """Identify resolved scenario references to exclude from runtime checks.

    Oversized diagnostics propagate ``MoleculeAssessmentLimitError`` so failed
    static assessment cannot silently fall back to runtime playbook execution.

    Args:
        files: Uploaded snapshot paths mapped to bytes.

    Returns:
        Snapshot-relative playbooks assessed statically, including shared files.

    """
    return _molecule_assessment(files)[1]


def molecule_playbook_closure(files: Mapping[str, bytes]) -> tuple[frozenset[str], bool]:
    """Return static playbook paths and whether their discovery is incomplete.

    Args:
        files: Uploaded snapshot paths mapped to bytes.

    Returns:
        Discovered paths and whether the closure is incomplete.
    """
    _, paths, incomplete, _truncated = _molecule_assessment(files)
    return paths, incomplete


def molecule_runtime_exclusions(files: Mapping[str, bytes]) -> tuple[frozenset[str], bool, bool]:
    """Return playbooks to exclude from runtime checks and the closure status.

    Scenario content that is statically identified is excluded from runtime
    syntax-checking. Discovery can also be incomplete because a reference needs
    unavailable context; that only leaves externally referenced playbooks
    unconfirmed and does not invalidate the identified exclusions, so callers
    can still check the remainder. Truncated discovery is different: the
    reachable playbook set is unknown, so runtime results cannot be trusted.
    Oversized diagnostics propagate ``MoleculeAssessmentLimitError`` so a failed
    static assessment cannot silently fall back to runtime playbook execution.

    Args:
        files: Uploaded snapshot paths mapped to bytes.

    Returns:
        Discovered paths, whether discovery is incomplete, and whether it was
        truncated before the reachable playbook set was known.
    """
    _, paths, incomplete, truncated = _molecule_assessment(files)
    return paths, incomplete, truncated
