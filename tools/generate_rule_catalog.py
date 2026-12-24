#!/usr/bin/env python3
"""Generate the rule catalog and remediation tier report.

Outputs (regenerated in CI and by the ``rule-catalog`` prek hook):

  - docs/user/rules/RULE_CATALOG.md
  - docs/contributor/rules/REMEDIATION_TIER_REPORT.md

Discovers rules from OPA (.rego), Native (GraphRule subclasses), Ansible
(explicit imports), and Gitleaks.  For each rule, reports:

  - validator, description, severity (ADR-043), scope, remediation tier
  - whether a deterministic fixer (transform) exists
  - whether the implementation exists (code, not just a doc stub)
  - whether tests exist (Rego _test.rego or pytest files referencing the ID)

Run from repo root:  python tools/generate_rule_catalog.py
Or via prek hook:    triggered on rule source changes.

Outputs:
  - docs/user/rules/RULE_CATALOG.md
  - docs/contributor/rules/REMEDIATION_TIER_REPORT.md
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

NATIVE_DIR = REPO_ROOT / "src" / "apme_engine" / "graph" / "rules"
FILE_RULES_DIR = REPO_ROOT / "src" / "apme_engine" / "validators" / "native" / "rules"
ENGINE_SRC_DIR = REPO_ROOT / "src" / "apme_engine"
OPA_DIR = REPO_ROOT / "src" / "apme_engine" / "validators" / "opa" / "bundle"
ANSIBLE_DIR = REPO_ROOT / "src" / "apme_engine" / "validators" / "ansible" / "rules"
GITLEAKS_DIR = REPO_ROOT / "src" / "apme_engine" / "validators" / "gitleaks"
TESTS_DIR = REPO_ROOT / "tests"
INTEGRATION_TEST = TESTS_DIR / "rule_doc_integration_test.py"
TRANSFORMS_INIT = REPO_ROOT / "src" / "apme_engine" / "remediation" / "transforms" / "__init__.py"
OUTPUT = REPO_ROOT / "docs" / "user" / "rules" / "RULE_CATALOG.md"
REMEDIATION_OUTPUT = REPO_ROOT / "docs" / "contributor" / "rules" / "REMEDIATION_TIER_REPORT.md"

sys.path.insert(0, str(REPO_ROOT / "tools"))
from rule_analysis import (  # noqa: E402
    FQCN_MANUAL_REVIEW_RULES,
    RuleMetadata,
    enrich_rule,
    tier3_breakdown_reason,
)

_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---", re.DOTALL)
_KV = re.compile(r"^(\w+):\s*(.+)$", re.MULTILINE)
_NATIVE_RULE_ID = re.compile(r'rule_id:\s*str\s*=\s*"([^"]+)"')
_OPA_RULE_ID = re.compile(r'"rule_id":\s*"([^"]+)"')
_ANSIBLE_CONST = re.compile(r'RULE_ID\s*=\s*"([^"]+)"')
_ANSIBLE_INLINE = re.compile(r'"rule_id":\s*"([^"]+)"')
_REG_CALL = re.compile(r'reg\.register(?:_node|_context)?\(\s*"([^"]+)"')

_SKIP_NATIVE_STEMS = {
    "__init__",
    "base_rule",
    "sample_rule",
    "graph_rule_base",
    "_module_risk_mapping",
    # L037's old graph heuristic is disabled and superseded by semantic
    # module resolution emitted from the Ansible plugin-introspection pass.
    "L037_unresolved_module_graph",
}


@dataclass
class Rule:
    """A single rule entry for the catalog."""

    rule_id: str
    validator: str
    description: str
    severity: str = ""
    has_impl: bool = False
    has_test: bool = False
    has_fixer: bool = False
    has_doc: bool = False
    impl_file: str = ""
    test_files: list[str] = field(default_factory=list)
    status: str = ""
    status_reason: str = ""


def _parse_frontmatter(path: Path) -> dict[str, str]:
    """Parse YAML-ish frontmatter from a markdown file.

    Uses ``yaml.safe_load`` for correct handling of multiline scalars
    (folded ``>``, literal ``|``, etc.).  Falls back to regex extraction
    when PyYAML is unavailable.

    Args:
        path: Path to the markdown file.

    Returns:
        Dict of frontmatter key-value pairs.
    """
    text = path.read_text(encoding="utf-8")
    m = _FRONTMATTER.match(text)
    if not m:
        return {}
    raw = m.group(1)
    try:
        import yaml

        parsed = yaml.safe_load(raw)
        if isinstance(parsed, dict):
            return {str(k): str(v).strip() for k, v in parsed.items() if v is not None}
    except ImportError:
        print(
            f"WARNING: PyYAML not available; using regex fallback for {path}",
            file=sys.stderr,
        )
    except yaml.YAMLError as exc:
        print(f"WARNING: YAML parse error in {path}: {exc}; falling back to regex", file=sys.stderr)
    pairs = _KV.findall(raw)
    return {k: v.strip("\"'") for k, v in pairs}


def _implementation_exists(implementation: str) -> bool:
    """Resolve a file-rule ``implementation:`` path to real code.

    File-rule docs keep their frontmatter next to the Native rule docs, but the
    shared static analysis they point at may live outside the validator package
    (e.g. the neutral ``apme_engine.molecule`` package). Names are therefore
    resolved against the rule-doc directory first and the package root second.

    Args:
        implementation: ``implementation`` frontmatter value.

    Returns:
        True when the referenced file exists relative to either base.
    """
    return any((base / implementation).is_file() for base in (FILE_RULES_DIR.parent, ENGINE_SRC_DIR))


def _get_severity(rule_id: str) -> str:
    """Look up severity from apme_engine.graph.severity.

    Args:
        rule_id: Rule identifier.

    Returns:
        Severity label string.
    """
    try:
        from apme_engine.graph.severity import get_severity, severity_to_label

        return severity_to_label(get_severity(rule_id))
    except Exception:
        return ""


def _get_fixable_ids() -> set[str]:
    """Return set of rule_ids that have deterministic fixers.

    Returns:
        Set of rule_id strings with registered transforms.
    """
    try:
        from apme_engine.remediation.transforms import build_default_registry

        reg = build_default_registry()
        return set(reg.rule_ids)
    except Exception:
        pass

    if TRANSFORMS_INIT.exists():
        src = TRANSFORMS_INIT.read_text(encoding="utf-8")
        ids = set(_REG_CALL.findall(src))
        if ids:
            print(f"NOTE: loaded {len(ids)} fixer IDs from source (runtime import unavailable)", file=sys.stderr)
            return ids

    print("WARNING: could not determine fixable rule IDs", file=sys.stderr)
    return set()


def _is_incidental_reference(rule_id: str, text: str, filename: str) -> bool:
    """Check if a rule_id mention in a test file is just fixture/example data.

    A reference is considered incidental if the test file doesn't import or
    instantiate anything related to the rule.  Files named after rule
    categories (e.g. ``test_ansible_rules.py``) or containing a class/def
    whose name includes the rule ID are genuine.

    Args:
        rule_id: Rule identifier found in the file.
        text: Full file content.
        filename: Base filename.

    Returns:
        True if the reference is likely incidental fixture data.
    """
    rid_lower = rule_id.lower().replace("-", "_")
    if rid_lower in filename.lower():
        return False
    rule_context = re.compile(
        rf"(?:class\s+\w*{re.escape(rule_id)}\w*|"
        rf"def\s+test_\w*{re.escape(rid_lower)}\w*|"
        rf"import\s+.*{re.escape(rule_id)}|"
        rf"Rule.*{re.escape(rule_id)})",
        re.IGNORECASE,
    )
    if rule_context.search(text):
        return False
    rule_id_assignment = re.compile(rf'rule_id\s*[=:]\s*["\']{re.escape(rule_id)}["\']')
    return not rule_id_assignment.search(text)


_RULE_RANGE_IN_MODULE = re.compile(r"([A-Z])(\d+)_\1(\d+)_")
_SINGLE_RULE_ID = re.compile(r"[A-Z]\d+")


def _rule_ids_from_module_name(module_fragment: str) -> set[str]:
    """Expand grouped rule modules (e.g. M001_M004_introspect) to rule IDs.

    Args:
        module_fragment: Import path segment or module stem.

    Returns:
        Rule IDs covered by a range module name, or empty set.
    """
    m = _RULE_RANGE_IN_MODULE.search(module_fragment)
    if not m:
        return set()
    letter, start_s, end_s = m.group(1), m.group(2), m.group(3)
    start, end = int(start_s), int(end_s)
    if end < start or end - start > 50:
        return set()
    width = max(len(start_s), len(end_s))
    return {f"{letter}{i:0{width}d}" for i in range(start, end + 1)}


def _rule_ids_from_imports(text: str) -> set[str]:
    """Extract rule IDs from ``from ... import`` statements (incl. parenthesized).

    Args:
        text: Python source of a test module.

    Returns:
        Rule IDs implied by imported module fragments and symbol names.
    """
    ids: set[str] = set()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return ids
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        module_parts = node.module.split(".") if node.module else []
        is_rule_package = "rules" in module_parts or "validators" in module_parts
        if node.module:
            for fragment in node.module.split("."):
                ids.update(_rule_ids_from_module_name(fragment))
        for alias in node.names:
            ids.update(_rule_ids_from_module_name(alias.name))
            if is_rule_package and _SINGLE_RULE_ID.fullmatch(alias.name):
                ids.add(alias.name)
    return ids


_TEST_CACHE: dict[str, list[str]] | None = None


def _get_test_cache() -> dict[str, list[str]]:
    """Build a cache of rule_id -> list of test files.

    Rules in _GRAPH_RULE_KNOWN_FAILURES whose only test reference is
    rule_doc_integration_test.py are excluded — a skip is not a test.

    Returns:
        Dict mapping rule_id strings to lists of test filenames.
    """
    global _TEST_CACHE  # noqa: PLW0603
    if _TEST_CACHE is not None:
        return _TEST_CACHE

    cache: dict[str, list[str]] = {}
    if not TESTS_DIR.is_dir():
        _TEST_CACHE = cache
        return cache

    all_rule_id_pat = re.compile(r'["\']((?:A|L|M|R|P)\d+|SEC:[a-zA-Z0-9_*-]+)["\']')
    import_rule_id_pat = re.compile(
        r"(?:from\s+\S+\.(?:rules|validators)\.\S*(?:_|\b)([A-Z]\d+)|"
        r"class\s+\w*?([A-Z]\d+)\w*(?:Rule|Test)|"
        r"def\s+test_\w*?([a-z]\d+))",
    )
    for py in sorted(TESTS_DIR.rglob("*.py")):
        if py.name.startswith("_"):
            continue
        try:
            text = py.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = py.relative_to(TESTS_DIR).as_posix()
        seen_ids: set[str] = set()
        for m in all_rule_id_pat.finditer(text):
            rid = m.group(1)
            if _is_incidental_reference(rid, text, py.name):
                continue
            seen_ids.add(rid)
        for m in import_rule_id_pat.finditer(text):
            rid = (m.group(1) or m.group(2) or (m.group(3) or "").upper()).strip()
            if rid:
                seen_ids.add(rid)
        seen_ids.update(_rule_ids_from_imports(text))
        for rid in seen_ids:
            # L037's active implementation now runs through the Ansible
            # plugin loader. The older graph heuristic, generic remediation
            # classification, and protobuf conversion tests do not exercise
            # the current validator behavior.
            if rid == "L037" and rel in {
                "test_task_local_graph_rules_batch2.py",
                "test_remediation_part1.py",
                "test_violation_convert.py",
            }:
                continue
            cache.setdefault(rid, [])
            if rel not in cache[rid]:
                cache[rid].append(rel)

    known_failures = _get_known_failure_ids()
    for rid in known_failures:
        files = cache.get(rid, [])
        real = [f for f in files if f != "rule_doc_integration_test.py"]
        if real:
            cache[rid] = real
        else:
            cache.pop(rid, None)

    _TEST_CACHE = cache
    return cache


def _get_known_failure_ids() -> set[str]:
    """Parse rule IDs from _GRAPH_RULE_KNOWN_FAILURES in the integration test.

    Returns:
        Set of rule_id strings that are known integration-test skips.
    """
    if not INTEGRATION_TEST.exists():
        return set()
    text = INTEGRATION_TEST.read_text(encoding="utf-8", errors="replace")
    return set(re.findall(r'^\s*"([A-Z]\d+)":', text, re.MULTILINE))


def _find_doc(rule_id: str, doc_dir: Path) -> Path | None:
    """Find the .md doc file for a rule ID.

    Args:
        rule_id: Rule ID to find.
        doc_dir: Directory to search.

    Returns:
        Path to .md file or None.
    """
    exact = doc_dir / f"{rule_id}.md"
    if exact.exists():
        return exact
    for md in doc_dir.glob("*.md"):
        if md.name == "README.md":
            continue
        if md.stem.startswith(rule_id):
            return md
    return None


_VALIDATOR_NAMES: dict[str, str] = {
    "opa": "OPA",
    "native": "Native",
    "ansible": "Ansible",
    "gitleaks": "Gitleaks",
}


def _normalize_validator(raw: str) -> str:
    """Normalize a validator name preserving canonical casing.

    Args:
        raw: Raw validator string from frontmatter.

    Returns:
        Canonical validator name, defaulting to ``Native``.
    """
    if not raw:
        return "Native"
    normalized = _VALIDATOR_NAMES.get(raw.lower().strip())
    if normalized is None:
        print(f"WARNING: unknown validator '{raw}' in frontmatter; defaulting to Native", file=sys.stderr)
        return "Native"
    return normalized


def _collect_opa_rules() -> list[Rule]:
    """Collect rules from OPA bundle.

    Returns:
        List of Rule objects for OPA rules.
    """
    rules: list[Rule] = []
    for rego in sorted(OPA_DIR.glob("*.rego")):
        if rego.name.endswith("_test.rego") or rego.name.startswith("_"):
            continue
        text = rego.read_text(encoding="utf-8", errors="replace")
        m = _OPA_RULE_ID.search(text)
        if not m:
            continue
        rid = m.group(1)
        doc = _find_doc(rid, OPA_DIR)
        fm = _parse_frontmatter(doc) if doc else {}
        test_rego = OPA_DIR / f"{rego.stem}_test.rego"
        test_cache = _get_test_cache()
        pytest_files = test_cache.get(rid, [])

        rules.append(
            Rule(
                rule_id=rid,
                validator="OPA",
                description=fm.get("description", ""),
                has_impl=True,
                impl_file=rego.name,
                has_doc=doc is not None,
                has_test=test_rego.exists() or bool(pytest_files),
                test_files=([test_rego.name] if test_rego.exists() else []) + pytest_files,
            )
        )
    return rules


def _collect_native_rules() -> list[Rule]:
    """Collect rules from Native validator Python files.

    Returns:
        List of Rule objects for Native rules.
    """
    rules: list[Rule] = []
    doc_only_ids: set[str] = set()

    for py in sorted(NATIVE_DIR.glob("*.py")):
        if py.name.endswith("_test.py") or py.stem in _SKIP_NATIVE_STEMS:
            continue
        text = py.read_text(encoding="utf-8", errors="replace")
        m = _NATIVE_RULE_ID.search(text)
        if not m:
            continue
        rid = m.group(1)
        doc = _find_doc(rid, NATIVE_DIR)
        fm = _parse_frontmatter(doc) if doc else {}
        test_cache = _get_test_cache()
        pytest_files = test_cache.get(rid, [])

        rules.append(
            Rule(
                rule_id=rid,
                validator="Native",
                description=fm.get("description", ""),
                has_impl=True,
                impl_file=py.name,
                has_doc=doc is not None,
                has_test=bool(pytest_files),
                test_files=pytest_files,
            )
        )
        doc_only_ids.add(rid)

    for md in sorted(NATIVE_DIR.glob("*.md")):
        if md.name == "README.md" or md.name == "sample_rule.md":
            continue
        fm = _parse_frontmatter(md)
        rid = fm.get("rule_id", "")
        if not rid or rid in doc_only_ids:
            continue
        test_cache = _get_test_cache()
        pytest_files = test_cache.get(rid, [])

        fm_validator = _normalize_validator(fm.get("validator", ""))
        testable_status = fm.get("status", "") not in {"planned", "stub"}
        has_test = bool(pytest_files) and testable_status

        rules.append(
            Rule(
                rule_id=rid,
                validator=fm_validator,
                description=fm.get("description", ""),
                has_impl=False,
                impl_file="",
                has_doc=True,
                has_test=has_test,
                test_files=pytest_files if has_test else [],
                status=fm.get("status", ""),
                status_reason=fm.get("status_reason", ""),
            )
        )

    for md in sorted(FILE_RULES_DIR.glob("*.md")):
        fm = _parse_frontmatter(md)
        rid = fm.get("rule_id", "")
        implementation = fm.get("implementation", "")
        if not rid or not implementation:
            continue
        tests = _get_test_cache().get(rid, [])
        rules.append(
            Rule(
                rule_id=rid,
                validator="Native",
                description=fm.get("description", ""),
                has_impl=_implementation_exists(implementation),
                impl_file=implementation,
                has_doc=True,
                has_test=bool(tests),
                test_files=tests,
            )
        )
    return rules


def _collect_ansible_rules() -> list[Rule]:
    """Collect rules from Ansible validator.

    Returns:
        List of Rule objects for Ansible rules.
    """
    rules: list[Rule] = []
    if not ANSIBLE_DIR.is_dir():
        return rules

    for py in sorted(ANSIBLE_DIR.glob("*.py")):
        if py.name.startswith("_") or py.name.endswith("_test.py"):
            continue
        text = py.read_text(encoding="utf-8", errors="replace")
        found_ids: set[str] = set()
        for m in _ANSIBLE_CONST.finditer(text):
            found_ids.add(m.group(1))
        for m in _ANSIBLE_INLINE.finditer(text):
            found_ids.add(m.group(1))

        for rid in sorted(found_ids):
            doc = _find_doc(rid, ANSIBLE_DIR)
            fm = _parse_frontmatter(doc) if doc else {}
            test_cache = _get_test_cache()
            pytest_files = test_cache.get(rid, [])

            rules.append(
                Rule(
                    rule_id=rid,
                    validator="Ansible",
                    description=fm.get("description", ""),
                    has_impl=True,
                    impl_file=py.name,
                    has_doc=doc is not None,
                    has_test=bool(pytest_files),
                    test_files=pytest_files,
                )
            )

    return rules


def _collect_gitleaks_rules() -> list[Rule]:
    """Return a single Gitleaks rule entry.

    Returns:
        List with one Rule for Gitleaks SEC:*.
    """
    return [
        Rule(
            rule_id="SEC:*",
            validator="Gitleaks",
            description="Secret/credential detection (delegated to Gitleaks binary).",
            has_impl=True,
            impl_file="scanner.py",
            has_doc=False,
            has_test=any(k.startswith("SEC:") for k in _get_test_cache()),
        )
    ]


def _sort_key(rule: Rule) -> tuple[str, int]:
    """Return (prefix, number) for sorting rules by rule_id.

    Args:
        rule: Rule object.

    Returns:
        Tuple of (letter prefix, numeric portion) for sort ordering.
    """
    rid = rule.rule_id
    prefix = rid.rstrip("0123456789:*")
    num_str = rid[len(prefix) :].split(":")[0].split("*")[0]
    num = int(num_str) if num_str.isdigit() else 9999
    return (prefix, num)


def _escape_md_cell(text: str) -> str:
    r"""Escape unescaped pipe characters for use inside markdown table cells.

    Idempotent: already-escaped pipes (``\|``) are left unchanged.

    Args:
        text: Raw cell text.

    Returns:
        Text with unescaped ``|`` escaped as ``\|``.
    """
    return re.sub(r"(?<!\\)\|", r"\\|", text)


def _status_icon(ok: bool) -> str:
    """Return a checkmark or X for boolean status.

    Args:
        ok: Status value.

    Returns:
        Status indicator string.
    """
    return "Yes" if ok else "—"


def _collect_all_rules() -> list[Rule]:
    """Discover and sort all rules from every validator.

    Returns:
        Sorted list of Rule objects.
    """
    all_rules: list[Rule] = []
    all_rules.extend(_collect_opa_rules())
    all_rules.extend(_collect_native_rules())
    all_rules.extend(_collect_ansible_rules())
    all_rules.extend(_collect_gitleaks_rules())
    all_rules.sort(key=_sort_key)
    fixable = _get_fixable_ids()
    for r in all_rules:
        r.has_fixer = r.rule_id in fixable and r.rule_id not in FQCN_MANUAL_REVIEW_RULES
        r.severity = _get_severity(r.rule_id)
    return all_rules


def _enrich_all(rules: list[Rule]) -> list[RuleMetadata]:
    """Attach scope, tier, and severity-source metadata to discovered rules."""
    return [enrich_rule(r.rule_id, r.validator, r.description, r.has_fixer) for r in rules]


def _prefix_section() -> list[str]:
    """Return markdown lines for rule ID prefix conventions."""
    lines = [
        "## Rule ID Conventions",
        "",
        "Rule IDs identify the **type of check**, not the validator that runs it.",
        "The prefix is orthogonal to severity — see [ADR-043](../../../.sdlc/adrs/ADR-043-default-severity-assignment.md).",
        "",
        "| Prefix | Category | ID ranges |",
        "|--------|----------|-----------|",
        "| **L** | Lint (style, correctness, best practice) | L001–L199 |",
        "| **M** | Modernize (ansible-core migration) | M001–M099 |",
        "| **R** | Risk / security and advisory rules | R001–R501 |",
        "| **P** | Policy (legacy runtime validation) | P001–P099 |",
        "| **A** | AAP-specific (platform compatibility) | A001–A099 |",
        "| **SEC:** | Secrets (Gitleaks) | SEC:* |",
        "",
        "For ansible-lint name cross-references and historical renumbering, see",
        "[LINT_RULE_MAPPING.md](LINT_RULE_MAPPING.md).",
        "",
    ]
    return lines


def _severity_section() -> list[str]:
    """Return markdown lines for ADR-043 severity scale."""
    return [
        "## Severity Scale (ADR-043)",
        "",
        "Default severity is assigned from `src/apme_engine/graph/severity.py` using this decision tree:",
        "",
        "1. Security vulnerability? → **critical**",
        "2. Runtime breakage today? → **error**",
        "3. Imminent breakage or risky behavior? → **high**",
        "4. Probably a bug or anti-pattern? → **medium**",
        "5. Best practice / convention? → **low**",
        "6. Informational / style? → **info**",
        "",
        "Category prefix does **not** determine severity. For example, L057 (syntax) is **error**",
        "while L060 (line length) is **info** — both are L-rules.",
        "",
    ]


def _remediation_section(meta: list[RuleMetadata]) -> list[str]:
    """Return markdown lines summarizing remediation tiers."""
    auto = sum(1 for m in meta if m.remediation_tier == "auto")
    ai = sum(1 for m in meta if m.remediation_tier == "ai")
    manual = sum(1 for m in meta if m.remediation_tier == "manual")
    return [
        "## Remediation Tiers",
        "",
        "Routing follows `src/apme_engine/remediation/partition.py` (ADR-026 scope metadata):",
        "",
        "| Tier | Label | Count | Routing |",
        "|------|-------|-------|---------|",
        f"| 1 | auto | {auto} | Deterministic transform in registry — applied by `apme remediate` |",
        f"| 2 | ai | {ai} | Task/block scope, no fixer — AI proposes patch (Abbenay) |",
        f"| 3 | manual | {manual} | Play/role/collection scope, cross-file, or info severity |",
        "",
        "Full analysis and promotion candidates: [REMEDIATION_TIER_REPORT.md](../../contributor/rules/REMEDIATION_TIER_REPORT.md).",
        "",
    ]


def _locked_ansible_core_version() -> str:
    """Return the ansible-core version pinned in ``uv.lock``, or ``""``."""
    try:
        text = (REPO_ROOT / "uv.lock").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r'\[\[package\]\]\nname = "ansible-core"\nversion = "([^"]+)"', text)
    return m.group(1) if m else ""


def _version_tuple(spec: str) -> tuple[int, int] | None:
    """Return the minimum ``(major, minor)`` of a ``>=X.Y`` specifier, if any."""
    m = re.match(r">=\s*(\d+)\.(\d+)", spec.strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def _ansible_core_matrix_section(meta: list[RuleMetadata]) -> list[str]:
    """Return markdown lines for the ansible-core target matrix (ADR-057)."""
    versioned = [m for m in meta if m.ansible_core_version]
    if not versioned:
        return []

    locked = _locked_ansible_core_version()
    locked_tuple = _version_tuple(f">={locked}") if locked else None

    def sort_key(m: RuleMetadata) -> tuple[int, int, str]:
        target = _version_tuple(m.ansible_core_version)
        if not target:
            return (0, 0, m.rule_id)
        return (-target[0], -target[1], m.rule_id)

    lines = [
        "## ansible-core Target Matrix",
        "",
        "Modernization rules declare the ansible-core versions they apply to (ADR-057);",
        "rules without an entry are version-agnostic. The scan does not filter rules by",
        "these targets; this matrix lists the declared targets only.",
        "",
    ]
    if locked:
        lines.extend(
            [
                f"The locked development runtime is ansible-core **{locked}** (`uv.lock`).",
                "An **Applicable** value of **No** explicitly records a declared target above",
                "that runtime, which remains unsupported for validation until the runtime advances.",
                "",
            ]
        )

    header = "| Rule | Validator | Target ansible-core |"
    divider = "|------|-----------|---------------------|"
    if locked:
        header += f" Applicable at {locked} |"
        divider += "-----------------------|"
    lines.extend([header, divider])

    for m in sorted(versioned, key=sort_key):
        row = f"| {m.rule_id} | {m.validator} | {m.ansible_core_version} |"
        if locked:
            target = _version_tuple(m.ansible_core_version)
            reachable = "Yes" if target and locked_tuple and locked_tuple >= target else "No"
            row += f" {reachable} |"
        lines.append(row)

    lines.append("")
    return lines


def _coverage_gaps_section(all_rules: list[Rule], meta: list[RuleMetadata]) -> list[str]:
    """Build the coverage-gaps section of the rule catalog.

    Args:
        all_rules: All collected rules.
        meta: Enriched metadata for every rule.

    Returns:
        Markdown lines for the coverage gaps section.
    """
    lines: list[str] = []
    lines.append("## Coverage Gaps")
    lines.append("")

    no_impl = [r for r in all_rules if not r.has_impl]
    no_test = [r for r in all_rules if not r.has_test and r.has_impl]
    no_doc = [r for r in all_rules if not r.has_doc and r.has_impl]
    no_severity = [m for m in meta if m.severity_source == "fallback"]
    adr_mismatch = [m for m in meta if m.adr043_mismatch]

    resolved_statuses = {"stub", "delegated"}
    no_impl_resolved = [r for r in no_impl if r.status in resolved_statuses]
    no_impl_planned = [r for r in no_impl if r.status == "planned"]
    no_impl_unknown = [r for r in no_impl if r.status not in resolved_statuses and r.status != "planned"]

    if no_impl_unknown:
        lines.append(f"### Doc-only rules (no implementation) — {len(no_impl_unknown)}")
        lines.append("")
        for r in no_impl_unknown:
            lines.append(f"- **{r.rule_id}** ({r.validator}): {r.description}")
        lines.append("")

    if no_impl_planned:
        lines.append(f"### Planned rules (implementation pending) — {len(no_impl_planned)}")
        lines.append("")
        for r in no_impl_planned:
            reason = f" — {r.status_reason}" if r.status_reason else ""
            lines.append(f"- **{r.rule_id}** ({r.validator}): {r.description}{reason}")
        lines.append("")

    if no_impl_resolved:
        lines.append(f"### Resolved without implementation — {len(no_impl_resolved)}")
        lines.append("")
        for r in no_impl_resolved:
            label = "Delegated" if r.status == "delegated" else "Stub"
            reason = f" — {r.status_reason}" if r.status_reason else ""
            lines.append(f"- **{r.rule_id}** ({r.validator}): [{label}] {r.description}{reason}")
        lines.append("")

    if no_test:
        lines.append(f"### Implemented but untested — {len(no_test)}")
        lines.append("")
        for r in no_test:
            lines.append(f"- **{r.rule_id}** ({r.validator}): {r.description}")
        lines.append("")

    if no_doc:
        lines.append(f"### Implemented but undocumented — {len(no_doc)}")
        lines.append("")
        for r in no_doc:
            lines.append(f"- **{r.rule_id}** ({r.validator}): {r.description}")
        lines.append("")

    if no_severity:
        lines.append(f"### Missing from graph/severity.py (fallback to medium) — {len(no_severity)}")
        lines.append("")
        for m in no_severity:
            lines.append(f"- **{m.rule_id}** ({m.validator}): add to `SEVERITY_DEFAULTS` per ADR-043")
        lines.append("")

    if adr_mismatch:
        lines.append(f"### ADR-043 representative examples differ from assignment — {len(adr_mismatch)}")
        lines.append("")
        for m in adr_mismatch:
            lines.append(f"- **{m.rule_id}**: {m.adr043_mismatch}")
        lines.append("")

    if not no_impl and not no_test and not no_doc and not no_severity and not adr_mismatch:
        lines.append("All rules are implemented, tested, documented, and severity-assigned.")
        lines.append("")

    return lines


def _fixer_summary_section(all_rules: list[Rule], meta_by_id: dict[str, RuleMetadata]) -> list[str]:
    """Build the Tier 1 fixer summary section.

    Args:
        all_rules: All collected rules.
        meta_by_id: Enriched metadata keyed by rule id.

    Returns:
        Markdown lines for the fixer summary section.
    """
    lines: list[str] = []
    lines.append("## Fixer Summary (Tier 1)")
    lines.append("")
    lines.append("Deterministic fixers are auto-applied by `apme remediate`.")
    lines.append("")
    lines.append("| Rule ID | Severity | Scope | Description |")
    lines.append("|---------|----------|-------|-------------|")

    for r in all_rules:
        if r.has_fixer:
            m = meta_by_id[r.rule_id]
            lines.append(f"| {r.rule_id} | {r.severity} | {m.scope} | {_escape_md_cell(r.description)} |")

    lines.append("")
    return lines


def generate() -> str:
    """Collect all rules and return RULE_CATALOG.md content.

    Returns:
        Full markdown content for docs/user/rules/RULE_CATALOG.md.
    """
    all_rules = _collect_all_rules()
    meta = _enrich_all(all_rules)
    meta_by_id = {m.rule_id: m for m in meta}

    total = len(all_rules)
    impl_count = sum(1 for r in all_rules if r.has_impl)
    test_count = sum(1 for r in all_rules if r.has_test)
    doc_count = sum(1 for r in all_rules if r.has_doc)
    fixer_count = sum(1 for r in all_rules if r.has_fixer)
    validators = len({r.validator for r in all_rules})
    severity_resolved = sum(1 for m in meta if m.severity_source != "fallback")
    severity_fallback = sum(1 for m in meta if m.severity_source == "fallback")

    lines = [
        "# Rule Catalog",
        "",
        "<!-- AUTO-GENERATED by tools/generate_rule_catalog.py — do not edit by hand -->",
        "",
        f"**{total} rules** across {validators} validators — the single reference for every rule.",
        "",
        "| Metric | Count |",
        "|--------|-------|",
        f"| Implemented | {impl_count}/{total} |",
        f"| Tested | {test_count}/{total} |",
        f"| Documented | {doc_count}/{total} |",
        f"| Deterministic fixer (Tier 1) | {fixer_count}/{total} |",
        f"| Severity resolved (ADR-043 table or SEC: prefix) | {severity_resolved}/{total} |",
        f"| Severity fallback (medium default) | {severity_fallback}/{total} |",
        "",
    ]
    lines.extend(_prefix_section())
    lines.extend(_severity_section())
    lines.extend(_remediation_section(meta))
    lines.extend(_ansible_core_matrix_section(meta))
    lines.extend(
        [
            "## All Rules",
            "",
            "| Rule ID | Cat | Validator | Severity | Scope | Tier | Description | Impl | Test | Doc | Fix |",
            "|---------|-----|-----------|----------|-------|------|-------------|------|------|-----|-----|",
        ]
    )

    for r in all_rules:
        m = meta_by_id[r.rule_id]
        cat = r.rule_id.rstrip("0123456789:*").replace("SEC:", "SEC")
        lines.append(
            f"| {r.rule_id} | {cat} | {r.validator} | {r.severity} | {m.scope} | {m.remediation_tier} "
            f"| {_escape_md_cell(r.description)} "
            f"| {_status_icon(r.has_impl)} | {_status_icon(r.has_test)} "
            f"| {_status_icon(r.has_doc)} | {_status_icon(r.has_fixer)} |"
        )

    lines.append("")
    lines.append("## By Validator")
    lines.append("")

    validators_map: dict[str, list[Rule]] = {}
    for r in all_rules:
        validators_map.setdefault(r.validator, []).append(r)

    for vname in ("OPA", "Native", "Ansible", "Gitleaks"):
        vrules = validators_map.get(vname, [])
        if not vrules:
            continue
        v_impl = sum(1 for r in vrules if r.has_impl)
        v_test = sum(1 for r in vrules if r.has_test)
        v_fix = sum(1 for r in vrules if r.has_fixer)
        lines.append(f"### {vname} ({len(vrules)} rules, {v_impl} impl, {v_test} tested, {v_fix} fixers)")
        lines.append("")
        lines.append("| Rule ID | Severity | Scope | Tier | Description | Impl | Test | Doc | Fix |")
        lines.append("|---------|----------|-------|------|-------------|------|------|-----|-----|")
        for r in vrules:
            m = meta_by_id[r.rule_id]
            lines.append(
                f"| {r.rule_id} | {r.severity} | {m.scope} | {m.remediation_tier} "
                f"| {_escape_md_cell(r.description)} "
                f"| {_status_icon(r.has_impl)} | {_status_icon(r.has_test)} "
                f"| {_status_icon(r.has_doc)} | {_status_icon(r.has_fixer)} |"
            )
        lines.append("")

    lines.extend(_coverage_gaps_section(all_rules, meta))
    lines.extend(_fixer_summary_section(all_rules, meta_by_id))
    return "\n".join(lines)


def generate_remediation_report() -> str:
    """Return REMEDIATION_TIER_REPORT.md content.

    Returns:
        Full markdown for the remediation tier analysis report.
    """
    all_rules = _collect_all_rules()
    meta = _enrich_all(all_rules)

    auto = [m for m in meta if m.remediation_tier == "auto"]
    ai = [m for m in meta if m.remediation_tier == "ai"]
    manual = [m for m in meta if m.remediation_tier == "manual"]
    auto_candidates = [m for m in meta if m.auto_candidate and not m.has_fixer]
    ai_promote = [m for m in auto_candidates if m.remediation_tier == "ai"]
    manual_promote = [m for m in auto_candidates if m.remediation_tier == "manual"]

    total = len(meta)

    def pct(n: int) -> str:
        return f"{round(n * 100 / total)}%" if total else "0%"

    lines = [
        "# Remediation Tier Report",
        "",
        "<!-- AUTO-GENERATED by tools/generate_rule_catalog.py — do not edit by hand -->",
        "",
        "Analysis of default remediation routing for all rules. Regenerate with:",
        "`python tools/generate_rule_catalog.py`",
        "",
        "## Summary",
        "",
        f"| Tier | Count | % of {total} |",
        "|------|-------|--------|",
        f"| Tier 1 — auto (has transform) | {len(auto)} | {pct(len(auto))} |",
        f"| Tier 2 — AI (task/block, no fixer) | {len(ai)} | {pct(len(ai))} |",
        f"| Tier 3 — manual | {len(manual)} | {pct(len(manual))} |",
        "",
        "### Promotion potential",
        "",
        f"- **{len(ai_promote)}** Tier 2 rules could likely move to Tier 1 (mechanical transforms)",
        f"- **{len(manual_promote)}** Tier 3 rules have mechanical fixes blocked by scope",
        f"- **{len(ai)} - {len(ai_promote)} = {len(ai) - len(ai_promote)}** Tier 2 rules should stay AI (judgment/security)",
        "",
        "### Tier 3 breakdown",
        "",
        "| Reason | Count |",
        "|--------|-------|",
    ]
    tier3_reasons = (
        "info severity",
        "cross-file / data-flow context",
        "FQCN target or semantic equivalence needs review",
        "playbook scope",
        "collection scope",
        "role scope",
        "play scope",
        "inventory scope",
        "other",
    )
    reason_counts = {reason: 0 for reason in tier3_reasons}
    for m in manual:
        reason_counts[tier3_breakdown_reason(m)] += 1
    for reason in tier3_reasons:
        if reason_counts[reason]:
            lines.append(f"| {reason} | {reason_counts[reason]} |")
    lines.extend(
        [
            "",
            f"## Tier 1 — Auto ({len(auto)} rules)",
            "",
            "| Rule ID | Validator | Severity | Scope | Description |",
            "|---------|-----------|----------|-------|-------------|",
        ]
    )
    rule_by_id = {r.rule_id: r for r in all_rules}
    for m in sorted(auto, key=lambda x: x.rule_id):
        r = rule_by_id[m.rule_id]
        lines.append(f"| {m.rule_id} | {r.validator} | {m.severity} | {m.scope} | {_escape_md_cell(m.description)} |")

    lines.extend(
        [
            "",
            f"## Tier 2 — AI ({len(ai)} rules)",
            "",
            "### Could move to Tier 1 auto",
            "",
            "| Rule ID | Severity | Scope | Proposed transform |",
            "|---------|----------|-------|-------------------|",
        ]
    )
    for m in sorted(ai_promote, key=lambda x: x.rule_id):
        lines.append(f"| {m.rule_id} | {m.severity} | {m.scope} | {_escape_md_cell(m.auto_candidate or '')} |")

    lines.extend(
        [
            "",
            "### Should stay AI",
            "",
            "| Rule ID | Severity | Scope | Reason |",
            "|---------|----------|-------|--------|",
        ]
    )
    for m in sorted([x for x in ai if not x.auto_candidate], key=lambda x: x.rule_id):
        lines.append(f"| {m.rule_id} | {m.severity} | {m.scope} | {_escape_md_cell(m.remediation_reason)} |")

    lines.extend(
        [
            "",
            f"## Tier 3 — Manual ({len(manual)} rules)",
            "",
            "| Rule ID | Validator | Severity | Scope | Auto candidate? | Reason |",
            "|---------|-----------|----------|-------|-----------------|--------|",
        ]
    )
    for m in sorted(manual, key=lambda x: x.rule_id):
        r = rule_by_id[m.rule_id]
        cand = _escape_md_cell(m.auto_candidate) if m.auto_candidate else "—"
        lines.append(
            f"| {m.rule_id} | {r.validator} | {m.severity} | {m.scope} | {cand} "
            f"| {_escape_md_cell(m.remediation_reason)} |"
        )

    lines.append("")
    return "\n".join(lines)


def main() -> None:
    """Write RULE_CATALOG.md and REMEDIATION_TIER_REPORT.md to the docs tree."""
    catalog = generate()
    OUTPUT.write_text(catalog, encoding="utf-8")
    print(f"Wrote {OUTPUT} ({catalog.count(chr(10))} lines)")

    report = generate_remediation_report()
    REMEDIATION_OUTPUT.write_text(report, encoding="utf-8")
    print(f"Wrote {REMEDIATION_OUTPUT} ({report.count(chr(10))} lines)")


if __name__ == "__main__":
    main()
