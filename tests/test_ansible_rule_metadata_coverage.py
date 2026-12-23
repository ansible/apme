"""Pinned-metadata coverage for Ansible introspection rules (issue #1124).

Covers M002, M003, M004 and M048 against the ansible-core pinned by the project
lock file and against a synthetic collection whose routing metadata is pinned by
this file. Cases whose metadata is absent from the pinned ansible-core are
reported as coverage conditions (skips) instead of failures. community.general
cases name the observed version (14.1.0) in their skip message when the
collection is not installed.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import cast

import pytest

from apme_engine.validators.ansible.rules import M001_M004_introspect

_Finding = dict[str, object]
_TaskNode = dict[str, object]


def _task(module: str, *, line: int, key: str, collections: list[str] | None = None) -> _TaskNode:
    """Build a task node payload for the introspection rule.

    Args:
        module: Authored module or action name.
        line: One-based source line of the task.
        key: Stable task identifier.
        collections: Collection search order in scope for the task.

    Returns:
        Task node accepted by ``M001_M004_introspect.run``.
    """
    return {
        "original_module": module,
        "module": module,
        "file": "playbook.yml",
        "line": (line, line),
        "key": key,
        "collections_in_play": collections or [],
    }


def _run_core(tasks: list[_TaskNode]) -> list[_Finding]:
    """Run introspection against the ansible-core installed in this test venv.

    Args:
        tasks: Task nodes to resolve.

    Returns:
        Violation dicts from the introspection rule.
    """
    return M001_M004_introspect.run(tasks, Path(sys.prefix))


def _run_project(project: Path, tasks: list[_TaskNode]) -> list[_Finding]:
    """Run introspection against a project with pinned collection metadata.

    Args:
        project: Project root containing ``ansible_collections`` and ``ansible.cfg``.
        tasks: Task nodes to resolve.

    Returns:
        Violation dicts from the introspection rule.
    """
    return M001_M004_introspect.run(
        tasks,
        Path(sys.prefix),
        env_extra={
            "APME_ANSIBLE_TRUST_PROJECT_CODE": "true",
            "ANSIBLE_COLLECTIONS_PATH": str(project / "ansible_collections"),
            "ANSIBLE_CONFIG": str(project / "ansible.cfg"),
        },
        project_root=project,
    )


def _by_rule(findings: list[_Finding], rule_id: str) -> list[_Finding]:
    """Filter findings by rule ID.

    Args:
        findings: Violation dicts.
        rule_id: Rule identifier to keep.

    Returns:
        Findings whose ``rule_id`` matches.
    """
    return [finding for finding in findings if finding.get("rule_id") == rule_id]


def _paths(findings: list[_Finding], rule_id: str) -> list[str]:
    """Return the task paths reported for a rule, in scan order.

    Args:
        findings: Violation dicts.
        rule_id: Rule identifier to keep.

    Returns:
        Task ``path`` values for matching findings.
    """
    return [str(finding.get("path", "")) for finding in _by_rule(findings, rule_id)]


def _loader_metadata(name: str, *, action: bool) -> dict[str, object]:
    """Read routing metadata for a name from the pinned ansible-core.

    Args:
        name: Plugin name to resolve.
        action: Query the action loader instead of the module loader.

    Returns:
        Dict with ``resolved``, ``resolved_fqcn``, ``removed``, ``removal_msg``,
        ``redirects`` and ``deprecated``.
    """
    from ansible.errors import AnsiblePluginRemovedError
    from ansible.plugins.loader import action_loader, init_plugin_loader, module_loader

    init_plugin_loader()
    loader = action_loader if action else module_loader
    try:
        ctx = loader.find_plugin_with_context(name, ignore_deprecated=False, check_aliases=True)
    except AnsiblePluginRemovedError as exc:
        # Only ansible-core's tombstone error is a removal; unrelated loader
        # failures must not satisfy a coverage gate.
        return {
            "resolved": False,
            "resolved_fqcn": "",
            "removed": True,
            "removal_msg": str(exc),
            "redirects": [],
            "deprecated": False,
        }
    return {
        "resolved": bool(ctx.resolved),
        "resolved_fqcn": (getattr(ctx, "resolved_fqcn", "") or "") if ctx.resolved else "",
        "removed": False,
        "removal_msg": "",
        "redirects": [str(item) for item in (getattr(ctx, "redirect_list", None) or [])],
        "deprecated": bool(getattr(ctx, "deprecated", False)),
    }


def _core_version() -> str:
    """Return the pinned ansible-core version string.

    Returns:
        Version such as ``2.21.2``.
    """
    from ansible.release import __version__

    return str(__version__)


# Version the fixture observations were made against when the collection is
# not installed in the test environment.
_OBSERVED_COMMUNITY_GENERAL_VERSION = "14.1.0"


def _collection_version(namespace: str, name: str) -> str:
    """Return an installed collection's version, or ``""`` when it is absent.

    Args:
        namespace: Collection namespace, e.g. ``community``.
        name: Collection name, e.g. ``general``.

    Returns:
        Version from the collection's ``MANIFEST.json``, or an empty string.
    """
    try:
        spec = importlib.util.find_spec(f"ansible_collections.{namespace}.{name}")
    except ModuleNotFoundError:
        return ""
    if spec is None or not spec.submodule_search_locations:
        return ""
    manifest = Path(next(iter(spec.submodule_search_locations))) / "MANIFEST.json"
    if not manifest.is_file():
        return ""
    info = json.loads(manifest.read_text(encoding="utf-8")).get("collection_info", {})
    return str(info.get("version", "")) if isinstance(info, dict) else ""


def _require(condition: bool, reason: str) -> None:
    """Skip the current case when pinned metadata is absent.

    Args:
        condition: Whether the metadata needed by the case exists.
        reason: Coverage-condition explanation shown by pytest.
    """
    if not condition:
        pytest.skip(reason)


def test_core_deprecated_module_reports_m002() -> None:
    """A deprecated core module reports M002 at its task line while a builtin control stays clean."""
    _require(
        bool(_loader_metadata("ansible.builtin.apt_key", action=False)["deprecated"]),
        f"coverage condition: ansible-core {_core_version()} does not deprecate apt_key",
    )
    findings = _run_core(
        [
            _task("ansible.builtin.apt_key", line=6, key="m002-trigger"),
            _task("ansible.builtin.debug", line=10, key="m002-control"),
        ]
    )
    assert _paths(findings, "M002") == ["m002-trigger"]
    assert _by_rule(findings, "M002")[0]["line"] == 6


def test_core_action_redirect_reports_m003() -> None:
    """An action-side redirect reports M003 with its chain while the canonical control stays clean."""
    redirects = cast(list[object], _loader_metadata("ansible.builtin.yum", action=True)["redirects"])
    _require(
        len(redirects) > 1,
        f"coverage condition: ansible-core {_core_version()} exposes no yum redirect",
    )
    findings = _run_core(
        [
            _task("ansible.builtin.yum", line=6, key="m003-trigger"),
            _task("ansible.builtin.dnf", line=14, key="m003-control"),
        ]
    )
    m003 = _by_rule(findings, "M003")
    assert [finding["path"] for finding in m003] == ["m003-trigger"]
    # Action-side routing does not prove a module rewrite target.
    assert "resolved_fqcn" not in m003[0]
    assert cast(list[str], m003[0]["redirect_chain"])[-1] == "ansible.builtin.dnf"


def test_core_systemd_redirect_reports_m003_when_metadata_exists() -> None:
    """The systemd redirect case is asserted when the pinned core exposes it and recorded otherwise."""
    module_metadata = _loader_metadata("ansible.builtin.systemd", action=False)
    action_metadata = _loader_metadata("ansible.builtin.systemd", action=True)
    redirect_hops = max(
        len(cast(list[object], module_metadata["redirects"])),
        len(cast(list[object], action_metadata["redirects"])),
    )
    findings = _run_core(
        [
            _task("ansible.builtin.systemd", line=10, key="m003-systemd"),
            _task("ansible.builtin.systemd_service", line=18, key="m003-systemd-control"),
        ]
    )
    if redirect_hops <= 1:
        assert _by_rule(findings, "M003") == []
        pytest.skip(f"coverage condition: ansible-core {_core_version()} exposes no systemd redirect")
    assert _paths(findings, "M003") == ["m003-systemd"]


def test_core_action_tombstone_reports_m004() -> None:
    """A tombstoned action reports M004 while its maintained replacements stay clean."""
    metadata = _loader_metadata("ansible.builtin.include", action=True)
    _require(
        bool(metadata["removed"]),
        f"coverage condition: ansible-core {_core_version()} does not tombstone include",
    )
    findings = _run_core(
        [
            _task("ansible.builtin.include", line=6, key="m004-trigger"),
            _task("ansible.builtin.include_tasks", line=11, key="m004-control-1"),
            _task("ansible.builtin.debug", line=14, key="m004-control-2"),
        ]
    )
    assert _paths(findings, "M004") == ["m004-trigger"]
    assert "include" in str(_by_rule(findings, "M004")[0]["message"])


def test_collection_hipchat_tombstone_reports_m004() -> None:
    """community.general's hipchat tombstone reports M004 when the collection provides it."""
    version = _collection_version("community", "general")
    _require(
        bool(version),
        "coverage condition: community.general is not installed "
        f"(fixture observations used {_OBSERVED_COMMUNITY_GENERAL_VERSION})",
    )
    removed = bool(_loader_metadata("community.general.hipchat", action=False)["removed"]) or bool(
        _loader_metadata("community.general.hipchat", action=True)["removed"]
    )
    _require(
        removed,
        f"coverage condition: community.general {version} no longer tombstones hipchat",
    )
    findings = _run_core(
        [
            _task("community.general.hipchat", line=6, key="m004-hipchat"),
            _task("ansible.builtin.debug", line=11, key="m004-hipchat-control"),
        ]
    )
    assert _paths(findings, "M004") == ["m004-hipchat"]


def test_collection_systemd_builtin_twin_reports_m048() -> None:
    """community.general.systemd reports M048 when it and its builtin twin resolve."""
    version = _collection_version("community", "general")
    _require(
        bool(version),
        "coverage condition: community.general is not installed "
        f"(fixture observations used {_OBSERVED_COMMUNITY_GENERAL_VERSION})",
    )
    systemd = _loader_metadata("community.general.systemd", action=False)
    _require(
        bool(systemd["resolved"]),
        f"coverage condition: community.general {version} does not resolve community.general.systemd",
    )
    short_name = str(systemd["resolved_fqcn"]).rsplit(".", 1)[-1]
    twin = _loader_metadata(short_name, action=False)
    _require(
        str(twin["resolved_fqcn"]).startswith("ansible.builtin."),
        f"coverage condition: ansible-core {_core_version()} resolves no builtin twin for {short_name}",
    )
    findings = _run_core(
        [
            _task("community.general.systemd", line=6, key="m048-systemd"),
            _task("ansible.builtin.systemd_service", line=11, key="m048-systemd-control"),
        ]
    )
    assert [finding["path"] for finding in _by_rule(findings, "M048")] == ["m048-systemd"]


def test_ansible_legacy_copy_is_excluded_from_m048() -> None:
    """M048 keeps ansible.legacy out of scope because it is the local-override namespace.

    The shared fixture expects a hit for ``ansible.legacy.copy``, but the rule's
    documented contract excludes ``ansible.legacy``: suggesting
    ``ansible.builtin.copy`` there could bypass a project ``library/`` override.
    """
    findings = _run_core(
        [
            _task("ansible.legacy.copy", line=6, key="m048-legacy"),
            _task("ansible.builtin.copy", line=10, key="m048-control"),
        ]
    )
    assert _paths(findings, "M048") == []


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def metadata_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create collections with pinned deprecation, redirect, tombstone and twin metadata.

    Args:
        tmp_path_factory: Pytest factory for a module-scoped temporary directory.

    Returns:
        Project root containing ``ansible_collections`` and ``ansible.cfg``.
    """
    project = Path(tmp_path_factory.mktemp("ansible-metadata"))
    metadata = project / "ansible_collections" / "demo" / "metadata"
    modules = metadata / "plugins" / "modules"
    actions = metadata / "plugins" / "action"
    modules.mkdir(parents=True)
    actions.mkdir(parents=True)
    (metadata / "meta").mkdir()
    (metadata / "meta" / "runtime.yml").write_text(
        "plugin_routing:\n"
        "  modules:\n"
        "    deprecated_mod:\n"
        "      deprecation:\n"
        "        removal_version: 99.0.0\n"
        "        warning_text: demo.metadata.deprecated_mod is deprecated.\n"
        "    old_mod:\n"
        "      redirect: demo.metadata.middle_mod\n"
        "    middle_mod:\n"
        "      redirect: demo.metadata.new_mod\n"
        "    gone_mod:\n"
        "      tombstone:\n"
        "        removal_version: 99.0.0\n"
        "        warning_text: demo.metadata.gone_mod was removed.\n"
        "  action:\n"
        "    gone_action:\n"
        "      tombstone:\n"
        "        removal_version: 99.0.0\n"
        "        warning_text: demo.metadata.gone_action was removed.\n",
        encoding="utf-8",
    )
    for name in ("deprecated_mod", "middle_mod", "new_mod", "gone_mod"):
        (modules / f"{name}.py").write_text("DOCUMENTATION = ''\n", encoding="utf-8")
    # Action-only tombstone: the module loader has no entry for this name, so
    # only the action loader can report the removal.
    (actions / "gone_action.py").write_text(
        "from ansible.plugins.action import ActionBase\n"
        "\n"
        "\n"
        "class ActionModule(ActionBase):\n"
        "    def run(self, tmp=None, task_vars=None):\n"
        "        return super().run(tmp, task_vars)\n",
        encoding="utf-8",
    )

    twin = project / "ansible_collections" / "demo" / "twin"
    twin_modules = twin / "plugins" / "modules"
    twin_modules.mkdir(parents=True)
    (twin / "meta").mkdir()
    (twin / "meta" / "runtime.yml").write_text('requires_ansible: ">=2.9"\n', encoding="utf-8")
    (twin_modules / "copy.py").write_text("DOCUMENTATION = ''\n", encoding="utf-8")
    (twin_modules / "unique_thing.py").write_text("DOCUMENTATION = ''\n", encoding="utf-8")

    (project / "ansible.cfg").write_text("[defaults]\n", encoding="utf-8")
    return project


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def metadata_findings(metadata_project: Path) -> list[_Finding]:
    """Resolve every pinned metadata case in one introspection run.

    Args:
        metadata_project: Project with pinned collection metadata.

    Returns:
        Violation dicts for all trigger and control tasks.
    """
    return _run_project(
        metadata_project,
        [
            _task("demo.metadata.deprecated_mod", line=6, key="m002-trigger", collections=["demo.metadata"]),
            _task("demo.metadata.new_mod", line=10, key="m002-control", collections=["demo.metadata"]),
            _task("demo.metadata.old_mod", line=6, key="m003-trigger", collections=["demo.metadata"]),
            _task("demo.metadata.new_mod", line=14, key="m003-control", collections=["demo.metadata"]),
            _task("demo.metadata.gone_mod", line=6, key="m004-trigger", collections=["demo.metadata"]),
            _task("demo.metadata.new_mod", line=11, key="m004-control", collections=["demo.metadata"]),
            _task("demo.twin.copy", line=6, key="m048-trigger", collections=["demo.twin"]),
            _task("demo.twin.unique_thing", line=18, key="m048-control", collections=["demo.twin"]),
            _task("demo.metadata.gone_action", line=6, key="m004-action-trigger", collections=["demo.metadata"]),
            _task("demo.metadata.new_mod", line=12, key="m004-action-control", collections=["demo.metadata"]),
        ],
    )


def test_collection_deprecation_reports_m002(metadata_findings: list[_Finding]) -> None:
    """Pinned collection deprecation metadata produces M002 only for the trigger.

    Args:
        metadata_findings: Shared introspection findings.
    """
    assert _paths(metadata_findings, "M002") == ["m002-trigger"]


def test_collection_redirect_reports_m003(metadata_findings: list[_Finding]) -> None:
    """Pinned collection redirect metadata produces a full M003 chain only for the trigger.

    Args:
        metadata_findings: Shared introspection findings.
    """
    m003 = _by_rule(metadata_findings, "M003")
    assert [finding["path"] for finding in m003] == ["m003-trigger"]
    assert m003[0]["resolved_fqcn"] == "demo.metadata.new_mod"
    assert cast(list[str], m003[0]["redirect_chain"]) == [
        "demo.metadata.old_mod",
        "demo.metadata.middle_mod",
        "demo.metadata.new_mod",
    ]


def test_collection_tombstone_reports_m004(metadata_findings: list[_Finding]) -> None:
    """Pinned collection tombstone metadata produces M004 only for the triggers.

    Args:
        metadata_findings: Shared introspection findings.
    """
    assert _paths(metadata_findings, "M004") == ["m004-trigger", "m004-action-trigger"]


def test_collection_action_only_tombstone_reports_m004(metadata_findings: list[_Finding]) -> None:
    """An action-only tombstone reports M004 without a module-loader entry.

    Args:
        metadata_findings: Shared introspection findings.
    """
    m004_paths = _paths(metadata_findings, "M004")
    assert "m004-action-trigger" in m004_paths
    assert "m004-action-control" not in m004_paths


def test_collection_builtin_twin_reports_m048(metadata_findings: list[_Finding]) -> None:
    """A collection module with a builtin twin produces M048 while a unique name stays clean.

    Args:
        metadata_findings: Shared introspection findings.
    """
    m048 = _by_rule(metadata_findings, "M048")
    assert [finding["path"] for finding in m048] == ["m048-trigger"]
    assert m048[0]["resolved_fqcn"] == "ansible.builtin.copy"
    assert m048[0]["builtin_alternative"] == "ansible.builtin.copy"
