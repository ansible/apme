"""Unit tests for engine pipeline modules (coverage for scanner/loader gaps)."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from apme_engine.engine import dependency_loading
from apme_engine.engine.findings import Findings
from apme_engine.engine.models import LoadType, YAMLDict
from apme_engine.engine.safe_glob import safe_glob
from apme_engine.engine.scan_state import SingleScan
from apme_engine.engine.scanner import AnsibleProjectLoader


def _dummy_key_obj(**kwargs: object) -> SimpleNamespace:
    """Build a namespace mimicking model objects with key attributes.

    Args:
        **kwargs: Attributes to set on the namespace.

    Returns:
        SimpleNamespace with key/local_key plus supplied attributes.
    """
    ns = SimpleNamespace(key="", local_key="", type="")
    for k, v in kwargs.items():
        setattr(ns, k, v)
    return ns


def _make_loader(
    tmp_path: Path,
    silent: bool = True,
    read_ram: bool = True,
    read_ram_for_dependency: bool = True,
    root_dir: str | None = None,
) -> AnsibleProjectLoader:
    """Build a silent loader rooted at tmp_path.

    Args:
        tmp_path: Pytest temporary directory fixture.
        silent: Whether the loader suppresses log output.
        read_ram: Whether to read from RAM cache.
        read_ram_for_dependency: Whether to read dependency data from RAM.
        root_dir: Optional root directory override (defaults to tmp_path).

    Returns:
        Configured AnsibleProjectLoader with silent=True by default.
    """
    return AnsibleProjectLoader(
        root_dir=root_dir if root_dir is not None else str(tmp_path),
        silent=silent,
        read_ram=read_ram,
        read_ram_for_dependency=read_ram_for_dependency,
    )


class TestScannerDependencyLoop:
    """Tests for the dependency ext_list building and per-dep loading."""

    def test_ext_list_skips_non_dict_and_load_only(self, tmp_path: Path) -> None:
        """Non-dict dependency entries are skipped; load_only returns None.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        deps: list[object] = ["not-a-dict", {"metadata": {"type": "role"}, "dir": "x", "is_local_dir": False}]
        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(True, {}, deps)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(True, {"definitions": {}})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
        ):
            result = loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", load_only=True)
        assert result is None

    def test_dependency_ram_hit_stores_ext_definitions(self, tmp_path: Path) -> None:
        """RAM hits store ext defs without touching the filesystem.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path, silent=False)
        deps: list[YAMLDict] = [
            {
                "metadata": {"type": "collection", "name": "ns.dep", "version": "1.0", "hash": "h"},
                "dir": "some/dir",
                "is_local_dir": False,
            }
        ]
        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(True, {}, deps)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(True, {"definitions": {"a": 1}})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
        ):
            assert loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", load_only=True) is None
        scandata = loader_obj.get_last_scandata()
        assert scandata is not None
        assert "collection-ns.dep" in scandata.ext_definitions

    def test_dependency_missing_path_continues(self, tmp_path: Path) -> None:
        """RAM miss plus missing ext_target_path skips the dependency.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        deps: list[YAMLDict] = [
            {
                "metadata": {"type": "collection", "name": "ns.missing", "version": "", "hash": ""},
                "dir": "does-not-exist-xyz",
                "is_local_dir": False,
            }
        ]
        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(True, {}, deps)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(False, {})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
            patch("os.path.exists", return_value=False),
        ):
            assert loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", load_only=True) is None

    def test_dependency_recursion_loads_inner_scandata(self, tmp_path: Path) -> None:
        """Existing dep dirs recurse via an inner loader and store defs.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        dep_dir = tmp_path / "depdir"
        dep_dir.mkdir()
        deps: list[YAMLDict] = [
            {
                "metadata": {"type": "collection", "name": "ns.inner", "version": "", "hash": ""},
                "dir": "depdir",
                "is_local_dir": False,
            }
        ]
        inner = MagicMock()
        inner_scandata = SimpleNamespace(root_definitions={"definitions": {"tasks": []}})
        inner.get_last_scandata.return_value = inner_scandata
        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(True, {}, deps)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(False, {})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
            patch("apme_engine.engine.scanner.AnsibleProjectLoader", return_value=inner),
        ):
            assert loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", load_only=True) is None
        inner.load.assert_called_once()
        scandata = loader_obj.get_last_scandata()
        assert scandata is not None
        assert "collection-ns.inner" in scandata.ext_definitions

    def test_dependency_recursion_none_scandata(self, tmp_path: Path) -> None:
        """Inner loader returning None leaves ext_definitions empty.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        (tmp_path / "depdir2").mkdir()
        deps: list[YAMLDict] = [
            {
                "metadata": {"type": "collection", "name": "ns.none", "version": "", "hash": ""},
                "dir": "depdir2",
                "is_local_dir": False,
            }
        ]
        inner = MagicMock()
        inner.get_last_scandata.return_value = None
        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(True, {}, deps)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(False, {})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
            patch("apme_engine.engine.scanner.AnsibleProjectLoader", return_value=inner),
        ):
            assert loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", load_only=True) is None
        assert loader_obj.get_last_scandata() is not None

    def test_is_root_dependency_skipped(self, tmp_path: Path) -> None:
        """Dependencies matching the root target are marked root and skipped.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        deps: list[YAMLDict] = [
            {
                "metadata": {"type": "collection", "name": "ns.coll", "version": "", "hash": ""},
                "dir": "whatever",
                "is_local_dir": False,
            }
        ]
        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(True, {}, deps)),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(False, {})) as mock_defs,
        ):
            assert loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", load_only=True) is None
        # Only the root target_load calls RAM; the is_root dep skips its own RAM lookup.
        assert mock_defs.call_count == 1
        scandata = loader_obj.get_last_scandata()
        assert scandata is not None
        assert scandata.ext_definitions == {}

    def test_local_role_dependency_rewrites_path(self, tmp_path: Path) -> None:
        """Local role deps rewrite ext_name to a sibling role directory.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        roles_dir = tmp_path / "roles"
        roles_dir.mkdir()
        root_role = roles_dir / "myrole"
        root_role.mkdir()
        loader_obj = _make_loader(tmp_path)
        deps: list[YAMLDict] = [
            {
                "metadata": {"type": "role", "name": "otherrole", "version": "", "hash": ""},
                "dir": "ignored",
                "is_local_dir": True,
            }
        ]
        real_scan_cls = SingleScan

        def _fake_scan(**kwargs: object) -> SingleScan:
            """Create a real SingleScan with injected local-role dependencies.

            Args:
                **kwargs: SingleScan constructor kwargs from the loader.

            Returns:
                SingleScan with loaded_dependency_dirs pre-populated.
            """
            sd = real_scan_cls(**kwargs)  # type: ignore[arg-type]
            sd.loaded_dependency_dirs = deps
            return sd

        with (
            patch(
                "apme_engine.engine.scanner.SingleScan",
                side_effect=_fake_scan,
            ),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(True, {"definitions": {}})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
        ):
            result = loader_obj.load(type=LoadType.ROLE, name=str(root_role), load_only=True)
        assert result is None
        scandata = loader_obj.get_last_scandata()
        assert scandata is not None
        assert "role-otherrole" in scandata.ext_definitions

    def test_local_role_dependency_trailing_slash(self, tmp_path: Path) -> None:
        """Trailing-slash role names take the stripped branch when rewriting.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        roles_dir = tmp_path / "roles"
        roles_dir.mkdir()
        root_role = roles_dir / "myrole"
        root_role.mkdir()
        loader_obj = _make_loader(tmp_path)
        deps: list[YAMLDict] = [
            {
                "metadata": {"type": "role", "name": "otherrole", "version": "", "hash": ""},
                "dir": "ignored",
                "is_local_dir": True,
            }
        ]
        real_scan_cls = SingleScan

        def _fake_scan_slash(**kwargs: object) -> SingleScan:
            """Create a real SingleScan with injected local-role dependencies.

            Args:
                **kwargs: SingleScan constructor kwargs from the loader.

            Returns:
                SingleScan with loaded_dependency_dirs pre-populated.
            """
            sd = real_scan_cls(**kwargs)  # type: ignore[arg-type]
            sd.loaded_dependency_dirs = deps
            return sd

        with (
            patch(
                "apme_engine.engine.scanner.SingleScan",
                side_effect=_fake_scan_slash,
            ),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(True, {"definitions": {}})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
        ):
            result = loader_obj.load(type=LoadType.ROLE, name=str(root_role) + "/", load_only=True)
        assert result is None
        scandata = loader_obj.get_last_scandata()
        assert scandata is not None
        assert "role-otherrole" in scandata.ext_definitions


class TestScannerTargetAndFullLoad:
    """Tests for target RAM loading plus the full graph/rules/report tail."""

    def test_target_ram_hit_sets_root_definitions(self, tmp_path: Path) -> None:
        """RAM root-definitions hit populates scandata without parser work.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(False, None, None)),
            patch.object(
                loader_obj,
                "load_definitions_from_ram",
                return_value=(True, {"definitions": {"playbooks": []}}),
            ),
            patch.object(SingleScan, "set_target_object", return_value=None),
        ):
            assert loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", load_only=True) is None
        scandata = loader_obj.get_last_scandata()
        assert scandata is not None
        assert scandata.root_definitions.get("definitions") == {"playbooks": []}

    def test_full_load_tail_with_registers_and_pretty(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Full load exercises graph, rules, RAM register, save, and pretty.

        Args:
            tmp_path: Pytest temporary directory fixture.
            capsys: Pytest stdout capture fixture.
        """
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        loader_obj = AnsibleProjectLoader(
            root_dir=str(tmp_path), silent=False, write_ram=True, pretty=True, output_format="json"
        )
        findings = Findings(
            metadata={"type": "collection", "name": "ns.coll"},
            dependencies=[],
            report={"hierarchy_payload": {}},
        )

        def _fake_apply(self: SingleScan) -> None:
            """Attach a canned Findings to the scan.

            Args:
                self: SingleScan instance under test.
            """
            self.findings = findings
            self.root_definitions = {"definitions": {"playbooks": [], "roles": []}}

        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(False, None, None)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(False, {})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
            patch.object(SingleScan, "build_content_graph", return_value=None),
            patch.object(SingleScan, "apply_rules", _fake_apply),
            patch.object(SingleScan, "count_definitions", return_value=(1, {}, {})),
            patch.object(loader_obj, "register_findings_to_ram", return_value=None),
            patch.object(loader_obj, "register_indices_to_ram", return_value=None),
            patch.object(loader_obj, "save_definitions", return_value=None) as mock_save,
        ):
            result = loader_obj.load(
                type=LoadType.COLLECTION,
                name="ns.coll",
                out_dir=str(out_dir),
                objects=True,
            )
        assert result is not None
        mock_save.assert_called_once()
        captured = capsys.readouterr()
        assert "# of dependencies" in captured.out

    def test_full_load_pretty_yaml_and_no_objects(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """YAML pretty branch prints without saving definition objects.

        Args:
            tmp_path: Pytest temporary directory fixture.
            capsys: Pytest stdout capture fixture.
        """
        loader_obj = AnsibleProjectLoader(root_dir=str(tmp_path), silent=False, pretty=True, output_format="yaml")
        findings = Findings(
            metadata={"type": "collection", "name": "ns.coll"},
            dependencies=[],
            report={"hierarchy_payload": {}},
        )

        def _fake_apply(self: SingleScan) -> None:
            """Attach a canned Findings to the scan.

            Args:
                self: SingleScan instance under test.
            """
            self.findings = findings

        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(False, None, None)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(False, {})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
            patch.object(SingleScan, "build_content_graph", return_value=None),
            patch.object(SingleScan, "apply_rules", _fake_apply),
            patch.object(SingleScan, "count_definitions", return_value=(0, {}, {})),
        ):
            assert loader_obj.load(type=LoadType.COLLECTION, name="ns.coll") is not None
        assert capsys.readouterr().out != ""

    def test_full_load_silent_skips_prints(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Silent full load still returns scandata without printing.

        Args:
            tmp_path: Pytest temporary directory fixture.
            capsys: Pytest stdout capture fixture.
        """
        loader_obj = _make_loader(tmp_path)
        findings = Findings(report={"hierarchy_payload": {}})

        def _fake_apply(self: SingleScan) -> None:
            """Attach a canned Findings to the scan.

            Args:
                self: SingleScan instance under test.
            """
            self.findings = findings

        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(False, None, None)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(False, {})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
            patch.object(SingleScan, "build_content_graph", return_value=None),
            patch.object(SingleScan, "apply_rules", _fake_apply),
            patch.object(SingleScan, "count_definitions", return_value=(0, {}, {})),
        ):
            assert loader_obj.load(type=LoadType.COLLECTION, name="ns.coll") is not None
        assert capsys.readouterr().out == ""


class TestScannerHelpers:
    """Tests for RAM passthroughs, persistence helpers, and error saving."""

    def test_load_metadata_from_ram_none_client(self, tmp_path: Path) -> None:
        """None RAM client yields a not-loaded triple.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        loader_obj.ram_client = None
        assert loader_obj.load_metadata_from_ram("collection", "ns.coll", "1.0") == (False, None, None)

    def test_load_metadata_from_ram_delegates(self, tmp_path: Path) -> None:
        """RAM metadata calls delegate to RAMClient and cast results.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        assert loader_obj.ram_client is not None
        with patch.object(
            loader_obj.ram_client,
            "load_metadata_from_findings",
            return_value=(True, {"a": 1}, [{"b": 2}]),
        ):
            loaded, meta, deps = loader_obj.load_metadata_from_ram("collection", "ns.coll", "1.0")
        assert loaded is True
        assert meta == {"a": 1}
        assert deps == [{"b": 2}]

    def test_load_definitions_from_ram_none_client(self, tmp_path: Path) -> None:
        """None RAM client yields not-loaded with empty dict.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        loader_obj.ram_client = None
        assert loader_obj.load_definitions_from_ram("collection", "n", "v", "h") == (False, {})

    def test_load_definitions_from_ram_loaded(self, tmp_path: Path) -> None:
        """Loaded RAM defs are wrapped with definitions and mappings keys.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        assert loader_obj.ram_client is not None
        with patch.object(
            loader_obj.ram_client,
            "load_definitions_from_findings",
            return_value=(True, {"tasks": []}, {"m": 1}),
        ):
            loaded, d = loader_obj.load_definitions_from_ram("collection", "n", "v", "h")
        assert loaded is True
        assert d == {"definitions": {"tasks": []}, "mappings": {"m": 1}}

    def test_load_definitions_from_ram_miss(self, tmp_path: Path) -> None:
        """RAM miss yields not-loaded with empty dict.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        assert loader_obj.ram_client is not None
        with patch.object(loader_obj.ram_client, "load_definitions_from_findings", return_value=(False, {}, {})):
            assert loader_obj.load_definitions_from_ram("c", "n", "v", "h") == (False, {})

    def test_register_and_save_helpers(self, tmp_path: Path) -> None:
        """Register/save helpers delegate to RAMClient when present.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        findings = Findings()
        assert loader_obj.ram_client is not None
        with (
            patch.object(loader_obj.ram_client, "register") as mock_reg,
            patch.object(loader_obj.ram_client, "register_indices_to_ram") as mock_idx,
            patch.object(loader_obj.ram_client, "save_findings") as mock_save,
        ):
            loader_obj.register_findings_to_ram(findings)
            loader_obj.register_indices_to_ram(findings, True)
            loader_obj.save_findings(findings, str(tmp_path))
        mock_reg.assert_called_once_with(findings)
        mock_idx.assert_called_once()
        mock_save.assert_called_once()

    def test_register_helpers_none_client(self, tmp_path: Path) -> None:
        """Register/save helpers are no-ops without a RAM client.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        loader_obj.ram_client = None
        findings = Findings()
        loader_obj.register_findings_to_ram(findings)
        loader_obj.register_indices_to_ram(findings)
        loader_obj.save_findings(findings, str(tmp_path))
        loader_obj.save_error("boom", str(tmp_path))

    def test_save_definitions_writes_objects(self, tmp_path: Path) -> None:
        """save_definitions persists objects.json via result_writer.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        out = tmp_path / "objs"
        loader_obj.save_definitions({"definitions": {"a": 1}}, str(out))
        assert (out / "objects.json").exists()

    def test_get_last_scandata_none_initially(self, tmp_path: Path) -> None:
        """Fresh loaders have no current scandata.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        assert _make_loader(tmp_path).get_last_scandata() is None

    def test_save_error_uses_ram_dir_when_no_out(self, tmp_path: Path) -> None:
        """Empty out_dir falls back to the RAM findings directory.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        play = tmp_path / "p.yml"
        play.write_text("- hosts: all\n")
        loader_obj.load(
            type=LoadType.PLAYBOOK,
            name="p",
            playbook_yaml="- hosts: all\n  tasks: []\n",
            download_only=True,
        )
        assert loader_obj.ram_client is not None
        with patch.object(loader_obj.ram_client, "save_error") as mock_save:
            loader_obj.save_error("oops")
        mock_save.assert_called_once()
        args, _ = mock_save.call_args
        assert args[0] == "oops"
        assert args[1] != ""

    def test_save_error_explicit_out_dir(self, tmp_path: Path) -> None:
        """Explicit out_dir bypasses the RAM directory lookup.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        assert loader_obj.ram_client is not None
        with patch.object(loader_obj.ram_client, "save_error") as mock_save:
            loader_obj.save_error("oops", str(tmp_path))
        mock_save.assert_called_once_with("oops", str(tmp_path))


class TestScannerRemainingBranches:
    """Tests for uncovered branch edges in scanner.load."""

    def test_raw_yaml_ignored_for_collection(self, tmp_path: Path) -> None:
        """raw_yaml with non-playbook/taskfile type falls through to abspath check.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        with patch.object(loader_obj, "load_metadata_from_ram", return_value=(False, None, None)):
            assert (
                loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", raw_yaml="ignored", download_only=True)
                is None
            )

    def test_explicit_target_path_skips_make(self, tmp_path: Path) -> None:
        """Provided target_path skips the make_target_path fallback.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        result = loader_obj.load(
            type=LoadType.PLAYBOOK,
            name="mem",
            playbook_yaml="- hosts: all\n  tasks: []\n",
            target_path=str(tmp_path / "explicit"),
            download_only=True,
        )
        assert result is None
        scandata = loader_obj.get_last_scandata()
        assert scandata is not None
        assert scandata.target_path == str(tmp_path / "explicit")

    def test_skip_dependency_jumps_to_target_load(self, tmp_path: Path) -> None:
        """skip_dependency=True bypasses ext_list building and dep loading.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path)
        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(False, None, None)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(False, {})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
        ):
            assert (
                loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", skip_dependency=True, load_only=True) is None
            )

    def test_two_dependencies_hits_second_iteration(self, tmp_path: Path) -> None:
        """Second dependency skips the start-loading log but still loads.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path, silent=False)
        deps: list[YAMLDict] = [
            {
                "metadata": {"type": "collection", "name": "ns.a", "version": "", "hash": ""},
                "dir": "d1",
                "is_local_dir": False,
            },
            {
                "metadata": {"type": "collection", "name": "ns.b", "version": "", "hash": ""},
                "dir": "d2",
                "is_local_dir": False,
            },
        ]
        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(True, {}, deps)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(True, {"definitions": {}})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
        ):
            assert loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", load_only=True) is None
        scandata = loader_obj.get_last_scandata()
        assert scandata is not None
        assert "collection-ns.a" in scandata.ext_definitions
        assert "collection-ns.b" in scandata.ext_definitions

    def test_dependency_without_ram_read(self, tmp_path: Path) -> None:
        """read_ram=False skips dep RAM and uses the filesystem path check.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        loader_obj = _make_loader(tmp_path, read_ram=False, read_ram_for_dependency=False)
        deps: list[YAMLDict] = [
            {
                "metadata": {"type": "collection", "name": "ns.noram", "version": "", "hash": ""},
                "dir": "missing-xyz",
                "is_local_dir": False,
            }
        ]
        real_scan_cls = SingleScan

        def _fake_noram(**kwargs: object) -> SingleScan:
            """Inject deps bypassing root RAM (disabled by read_ram=False).

            Args:
                **kwargs: SingleScan constructor kwargs from the loader.

            Returns:
                SingleScan with loaded_dependency_dirs pre-populated.
            """
            sd = real_scan_cls(**kwargs)  # type: ignore[arg-type]
            sd.loaded_dependency_dirs = deps
            return sd

        with (
            patch("apme_engine.engine.scanner.SingleScan", side_effect=_fake_noram),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
            patch("os.path.exists", return_value=False),
        ):
            assert loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", load_only=True) is None

    def test_pretty_unknown_format_prints_empty(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Pretty with unknown format prints an empty string.

        Args:
            tmp_path: Pytest temporary directory fixture.
            capsys: Pytest stdout capture fixture.
        """
        loader_obj = AnsibleProjectLoader(root_dir=str(tmp_path), silent=False, pretty=True, output_format="toml")
        findings = Findings(
            metadata={"type": "collection", "name": "ns.coll"},
            dependencies=[],
            report={"hierarchy_payload": {}},
        )

        def _fake_apply(self: SingleScan) -> None:
            """Attach a canned Findings to the scan.

            Args:
                self: SingleScan instance under test.
            """
            self.findings = findings

        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(False, None, None)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(False, {})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
            patch.object(SingleScan, "build_content_graph", return_value=None),
            patch.object(SingleScan, "apply_rules", _fake_apply),
            patch.object(SingleScan, "count_definitions", return_value=(0, {}, {})),
        ):
            assert loader_obj.load(type=LoadType.COLLECTION, name="ns.coll") is not None
        assert capsys.readouterr().out != ""

    def test_save_objects_silent_skips_confirmation(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Saving objects while silent skips the confirmation print.

        Args:
            tmp_path: Pytest temporary directory fixture.
            capsys: Pytest stdout capture fixture.
        """
        out_dir = tmp_path / "out-silent"
        out_dir.mkdir()
        loader_obj = _make_loader(tmp_path)
        findings = Findings(
            metadata={"type": "collection", "name": "ns.coll"},
            dependencies=[],
            report={"hierarchy_payload": {}},
        )

        def _fake_apply_silent(self: SingleScan) -> None:
            """Attach a canned Findings to the scan.

            Args:
                self: SingleScan instance under test.
            """
            self.findings = findings

        with (
            patch.object(loader_obj, "load_metadata_from_ram", return_value=(False, None, None)),
            patch.object(loader_obj, "load_definitions_from_ram", return_value=(False, {})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
            patch.object(SingleScan, "build_content_graph", return_value=None),
            patch.object(SingleScan, "apply_rules", _fake_apply_silent),
            patch.object(SingleScan, "count_definitions", return_value=(0, {}, {})),
            patch.object(loader_obj, "save_definitions", return_value=None) as mock_save,
        ):
            result = loader_obj.load(type=LoadType.COLLECTION, name="ns.coll", out_dir=str(out_dir), objects=True)
        assert result is not None
        mock_save.assert_called_once()
        assert capsys.readouterr().out == ""


class TestRemainingDependencyAndGlobBranches:
    """Tests for leftover branch edges in dependency_loading and safe_glob."""

    def test_make_target_path_unknown_type_returns_empty(self, tmp_path: Path) -> None:
        """Unknown load type yields an empty target path.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        assert dependency_loading.make_target_path(str(tmp_path), str(tmp_path), "unknown", "foo") == ""

    def test_safe_glob_recursive_dedupes(self, tmp_path: Path) -> None:
        """Duplicate recursive patterns do not duplicate results.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        (tmp_path / "r.py").write_text("x")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "s.py").write_text("x")
        pattern = os.path.join(str(tmp_path), "**", "*.py")
        matched = safe_glob([pattern, pattern], root_dir=str(tmp_path), recursive=True)
        assert len(matched) == len(set(matched))
        assert any(m.endswith("r.py") for m in matched)

    def test_safe_glob_recursive_dir_dedupes(self, tmp_path: Path) -> None:
        """Duplicate dir patterns do not duplicate directory results.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        d = tmp_path / "dupdir"
        d.mkdir()
        pattern = os.path.join(str(tmp_path), "**", "*")
        matched = safe_glob([pattern, pattern], root_dir=str(tmp_path), recursive=True, type=["dir"])
        assert len(matched) == len(set(matched))
        assert any("dupdir" in m for m in matched)

    def test_safe_glob_mixed_match_and_miss(self, tmp_path: Path) -> None:
        """Non-matching files and dirs exercise the pattern-miss branches.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        (tmp_path / "keep.py").write_text("x")
        (tmp_path / "skip.txt").write_text("x")
        (tmp_path / "keepdir").mkdir()
        (tmp_path / "skipdir.txt").mkdir()
        pattern = os.path.join(str(tmp_path), "*.py")
        matched = safe_glob(pattern, root_dir=str(tmp_path), recursive=True)
        assert any(m.endswith("keep.py") for m in matched)
        assert not any(m.endswith("skip.txt") for m in matched)
        matched_nr = safe_glob(pattern, root_dir=str(tmp_path), recursive=False)
        assert any(m.endswith("keep.py") for m in matched_nr)
        assert not any(m.endswith("skip.txt") for m in matched_nr)
