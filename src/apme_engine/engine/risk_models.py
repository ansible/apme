"""Risk annotation models and filtering helpers."""

from __future__ import annotations

import builtins
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from apme_engine.engine.models import (
    Arguments,
    JSONSerializable,
    Location,
    LocationType,
    Variable,
)
from apme_engine.engine.utils import equal
from apme_engine.graph.types import YAMLDict, YAMLList, YAMLValue


class AnnotationDetail:
    """Base for risk annotation detail (transfer, package install, file change, etc.)."""


@dataclass
class NetworkTransferDetail(AnnotationDetail):
    """Source and destination locations for network transfer annotations.

    Attributes:
        src: Source Location.
        dest: Destination Location.
        is_mutable_src: True if src contains variable refs.
        is_mutable_dest: True if dest contains variable refs.

    """

    src: Location | None = None
    dest: Location | None = None
    is_mutable_src: bool = False
    is_mutable_dest: bool = False

    _src_arg: Arguments | None = None
    _dest_arg: Arguments | None = None

    def __post_init__(self) -> None:
        """Build src/dest Locations from _src_arg/_dest_arg if provided."""
        if self._src_arg:
            self.src = Location(_args=self._src_arg)
            if self._src_arg.is_mutable:
                self.is_mutable_src = True

        if self._dest_arg:
            self.dest = Location(_args=self._dest_arg)
            if self._dest_arg.is_mutable:
                self.is_mutable_dest = True


@dataclass
class InboundTransferDetail(NetworkTransferDetail):
    """Inbound transfer (e.g. get_url) annotation detail."""

    def __post_init__(self) -> None:
        """Delegate to NetworkTransferDetail.__post_init__."""
        super().__post_init__()


@dataclass
class OutboundTransferDetail(NetworkTransferDetail):
    """Outbound transfer (e.g. copy) annotation detail."""

    def __post_init__(self) -> None:
        """Delegate to NetworkTransferDetail.__post_init__."""
        super().__post_init__()


@dataclass
class PackageInstallDetail(AnnotationDetail):
    """Package install (yum, dnf, apt) annotation: pkg, version, options.

    Attributes:
        pkg: Package name or Arguments.
        version: Version string, Arguments, or list of Variables.
        is_mutable_pkg: True if pkg contains variable refs.
        disable_validate_certs: True if validate_certs is disabled.
        disable_gpg_check: True if GPG signature checking is disabled.
        allow_downgrade: True if allow_downgrade is set.

    """

    pkg: str | Arguments = ""
    version: str | Arguments | list[Variable] = ""
    is_mutable_pkg: bool = False
    disable_validate_certs: bool = False
    disable_gpg_check: bool = False
    allow_downgrade: bool = False

    _pkg_arg: Arguments | None = None
    _version_arg: Arguments | None = None
    _allow_downgrade_arg: Arguments | None = None
    _validate_certs_arg: Arguments | None = None
    _disable_gpg_check_arg: Arguments | None = None

    def __post_init__(self) -> None:
        """Build pkg/version from _pkg_arg/_version_arg if provided."""
        if self._pkg_arg:
            self.pkg = cast(str | Arguments, self._pkg_arg.raw)
            if self._pkg_arg.is_mutable:
                self.is_mutable_pkg = True
        if self._version_arg:
            self.version = self._version_arg.vars
        if self._allow_downgrade_arg and _convert_to_bool(self._allow_downgrade_arg.raw):
            self.allow_downgrade = True
        if self._validate_certs_arg and not _convert_to_bool(self._validate_certs_arg.raw):
            self.disable_validate_certs = True
        if self._disable_gpg_check_arg and _convert_to_bool(self._disable_gpg_check_arg.raw):
            self.disable_gpg_check = True


@dataclass
class KeyConfigChangeDetail(AnnotationDetail):
    """Key/config change (e.g. lineinfile state=absent) annotation detail.

    Attributes:
        is_deletion: True when state is absent.
        is_mutable_key: True if key contains variable refs.
        key: Config key string or list of Variables.

    """

    is_deletion: bool = False
    is_mutable_key: bool = False
    key: str | list[Variable] = ""

    _key_arg: Arguments | None = None
    _state_arg: Arguments | None = None

    def __post_init__(self) -> None:
        """Build key from _key_arg and check deletion state."""
        if self._key_arg:
            self.key = self._key_arg.vars
            if self._key_arg and self._key_arg.is_mutable:
                self.is_mutable_key = True
        if self._state_arg and self._state_arg.raw == "absent":
            self.is_deletion = True


@dataclass
class FileChangeDetail(AnnotationDetail):
    """File change (path, src, mode, state, unsafe_write) annotation detail.

    Attributes:
        path: Destination path Location.
        src: Source path Location.
        is_mutable_path: True if path has variable refs.
        is_mutable_src: True if src has variable refs.
        is_unsafe_write: True when unsafe_writes is enabled.
        is_deletion: True when state is absent.
        is_insecure_permissions: True when mode is 0777 or 1777.

    """

    path: Location | None = None
    src: Location | None = None
    is_mutable_path: bool = False
    is_mutable_src: bool = False
    is_unsafe_write: bool = False
    is_deletion: bool = False
    is_insecure_permissions: bool = False

    _path_arg: Arguments | None = None
    _src_arg: Arguments | None = None
    _mode_arg: Arguments | None = None
    _state_arg: Arguments | None = None
    _unsafe_write_arg: Arguments | None = None

    def __post_init__(self) -> None:
        """Build path/src Locations and check mode/state/unsafe_writes."""
        if self._mode_arg and self._mode_arg.raw in ["1777", "0777"]:
            self.is_insecure_permissions = True
        if self._state_arg and self._state_arg.raw == "absent":
            self.is_deletion = True
        if self._path_arg:
            self.path = Location(_args=self._path_arg)
            if self._path_arg.is_mutable:
                self.is_mutable_path = True
        if self._src_arg:
            self.src = Location(_args=self._src_arg)
            if self._src_arg.is_mutable:
                self.is_mutable_src = True
        if self._unsafe_write_arg and _convert_to_bool(self._unsafe_write_arg.raw):
            self.is_unsafe_write = True


execution_programs: list[str] = ["sh", "bash", "zsh", "fish", "ash", "python*", "java*", "node*"]
non_execution_programs: list[str] = ["tar", "gunzip", "unzip", "mv", "cp"]


@dataclass
class CommandExecDetail(AnnotationDetail):
    """Command execution annotation: command args and extracted exec file locations.

    Attributes:
        command: Arguments wrapping the shell/command string.
        exec_files: Locations of executable files parsed from the command.
        is_mutable_cmd: True if the command contains variable references.

    """

    command: Arguments | None = None
    exec_files: list[Location] = field(default_factory=list)
    is_mutable_cmd: bool = False

    def __post_init__(self) -> None:
        """Parse command into exec_files on construction."""
        if self.command and getattr(self.command, "is_mutable", False):
            self.is_mutable_cmd = True
        self.exec_files = self.extract_exec_files()

    def extract_exec_files(self) -> list[Location]:
        """Parse command arguments and extract executable file Locations.

        Returns:
            List of Location pointing to extracted exec files.

        """
        cmd_str: str | list[str] | YAMLDict = cast(
            "str | list[str] | YAMLDict", "" if not self.command else (self.command.raw or "")
        )
        if isinstance(cmd_str, list):
            cmd_str = " ".join(str(x) for x in cmd_str)
        elif isinstance(cmd_str, dict):
            cmd_str = str(cmd_str.get("cmd", ""))
        elif not isinstance(cmd_str, str):
            cmd_str = str(cmd_str) if cmd_str else ""
        lines: list[str] = cmd_str.splitlines()
        exec_files = []
        for line in lines:
            parts = []
            is_in_variable = False
            concat_p = ""
            for p in line.split(" "):
                if "{{" in p and "}}" not in p:
                    is_in_variable = True
                if "}}" in p:
                    is_in_variable = False
                concat_p += " " + p if concat_p != "" else p
                if not is_in_variable:
                    parts.append(concat_p)
                    concat_p = ""
            found_program = None
            for i, p in enumerate(parts):
                if i == 0:
                    program = p if "/" not in p else p.split("/")[-1]
                    # filter out some specific non-exec patterns
                    if program in non_execution_programs:
                        break
                    # if the command string is like "python {{ python_script_path }}",
                    # {{ python_script_path }} is the exec file instead of "python"
                    if program in execution_programs:
                        continue
                    # for the case that the program name is like "python-3.6"
                    for exec_p in execution_programs:
                        if exec_p[-1] == "*" and program.startswith(exec_p[:-1]):
                            continue
                if p.startswith("-"):
                    continue
                if found_program is None:
                    found_program = p
                    break
            if found_program and self.command:
                exec_file_name = found_program
                related_vars = [v for v in self.command.vars if v.name in exec_file_name]
                location_type = LocationType.FILE
                exec_file = Location(
                    type=location_type,
                    value=exec_file_name,
                    vars=related_vars,
                )
                exec_files.append(exec_file)
        return exec_files


def _convert_to_bool(a: YAMLValue) -> bool | None:
    """Convert YAML value to bool; supports bool and 'true'/'yes' strings.

    Args:
        a: Value to convert.

    Returns:
        Boolean or None if type is unsupported.

    """
    if type(a) is bool:
        return bool(a)
    if type(a) is str:
        return bool(a == "true" or a == "True" or a == "yes")
    return None


@dataclass
class Annotation(JSONSerializable):
    """Base annotation: key, value, rule_id, type.

    Attributes:
        key: Annotation key.
        value: Annotation value.
        rule_id: Rule that produced this annotation.
        type: Annotation subtype (e.g. variable_annotation, risk_annotation).
    """

    key: str = ""
    value: YAMLValue = None

    rule_id: str = ""

    # TODO: avoid Annotation variants and remove `type`
    type: str = ""


@dataclass
class VariableAnnotation(Annotation):
    """Annotation for variable usage (option_value from task args).

    Attributes:
        type: Always "variable_annotation".
        option_value: Arguments holding the variable reference.
    """

    type: str = "variable_annotation"
    option_value: Arguments = field(default_factory=lambda: Arguments())


class RiskType:
    """Base for risk type constants."""


class DefaultRiskType(RiskType):
    """Default risk categories (cmd_exec, inbound, outbound, file_change, etc.).

    Attributes:
        NONE: No risk.
        CMD_EXEC: Command execution risk.
        INBOUND: Inbound transfer risk.
        OUTBOUND: Outbound transfer risk.
        FILE_CHANGE: File change risk.
        SYSTEM_CHANGE: System change risk.
        NETWORK_CHANGE: Network change risk.
        CONFIG_CHANGE: Config change risk.
        PACKAGE_INSTALL: Package install risk.
        PRIVILEGE_ESCALATION: Privilege escalation risk.
    """

    NONE = ""
    CMD_EXEC = "cmd_exec"
    INBOUND = "inbound_transfer"
    OUTBOUND = "outbound_transfer"
    FILE_CHANGE = "file_change"
    SYSTEM_CHANGE = "system_change"
    NETWORK_CHANGE = "network_change"
    CONFIG_CHANGE = "config_change"
    PACKAGE_INSTALL = "package_install"
    PRIVILEGE_ESCALATION = "privilege_escalation"


@dataclass
class RiskAnnotation(Annotation, NetworkTransferDetail, CommandExecDetail):
    """Risk annotation combining base annotation with transfer/exec detail.

    Attributes:
        type: Always "risk_annotation".
        risk_type: Category of risk (e.g. cmd_exec, inbound_transfer).
    """

    type: str = "risk_annotation"
    risk_type: str | RiskType = ""

    @classmethod
    def init(
        cls: builtins.type[RiskAnnotation],
        risk_type: str | RiskType,
        detail: AnnotationDetail,
    ) -> RiskAnnotation:
        """Build a RiskAnnotation from risk_type and detail (copies detail attrs).

        Args:
            risk_type: Risk category string or RiskType.
            detail: AnnotationDetail whose attributes are copied.

        Returns:
            New RiskAnnotation instance.

        """
        anno = cls()
        anno.risk_type = risk_type
        # Walk MRO to collect annotations from all parent classes of the detail
        all_attrs: dict[str, Any] = {}  # type: ignore[explicit-any]
        for klass in reversed(type(detail).__mro__):
            all_attrs.update(getattr(klass, "__annotations__", {}))
        for attr_name in all_attrs:
            if attr_name.startswith("_"):
                continue
            val = getattr(detail, attr_name, None)
            setattr(anno, attr_name, val)
        return anno

    def equal_to(self, anno: RiskAnnotation) -> bool:
        """Return True if type, risk_type, and __dict__ match the other annotation.

        Args:
            anno: Other RiskAnnotation to compare.

        Returns:
            True if fully equal.

        """
        if self.type != anno.type:
            return False
        if self.risk_type != anno.risk_type:
            return False
        self_dict = self.__dict__
        anno_dict = anno.__dict__
        return bool(equal(self_dict, anno_dict))


@dataclass
class FindCondition:
    """Condition for matching risk annotations in search."""

    def check(self, anno: RiskAnnotation) -> bool:
        """Return True if the annotation matches this condition.

        Args:
            anno: Annotation to test.

        Returns:
            True if matched.

        Raises:
            NotImplementedError: Subclasses must implement this method.

        """
        raise NotImplementedError


@dataclass
class AnnotationCondition:
    """Composite condition: risk type and optional attribute checks.

    Attributes:
        type: Risk type to match.
        attr_conditions: List of (attr_name, expected_value) to match.
    """

    type: str | RiskType = ""
    attr_conditions: list[tuple[str, YAMLValue]] = field(default_factory=list)

    def risk_type(self, risk_type: str | RiskType) -> AnnotationCondition:
        """Set risk type and return self for chaining.

        Args:
            risk_type: Risk category to match.

        Returns:
            Self for chaining.

        """
        self.type = risk_type
        return self

    def attr(self, key: str, val: YAMLValue) -> AnnotationCondition:
        """Add an attribute condition and return self for chaining.

        Args:
            key: Attribute name.
            val: Expected value.

        Returns:
            Self for chaining.

        """
        self.attr_conditions.append((key, val))
        return self


@dataclass
class AttributeCondition(FindCondition):
    """Match annotation by attribute name and optional value.

    Attributes:
        attr: Attribute name to check.
        result: Expected value (None means "truthy").
    """

    attr: str | None = None
    result: YAMLValue = None

    def check(self, anno: RiskAnnotation) -> bool:
        """Return True if the annotation attribute matches.

        Args:
            anno: Annotation to test.

        Returns:
            True if attr value matches expected result.

        """
        if self.attr and hasattr(anno, self.attr):
            anno_value = getattr(anno, self.attr, None)
            if anno_value == self.result:
                return True
            if self.result is None and isinstance(anno_value, bool) and anno_value:
                return True
        return False


class _RiskAnnotationChecker(Protocol):
    """Protocol for checker callables that take a RiskAnnotation and return bool or None."""

    def __call__(self, anno: RiskAnnotation, **kwargs: YAMLValue) -> bool | None:
        """Check a risk annotation.

        Args:
            anno: Annotation to check.
            **kwargs: Extra arguments for the checker.

        Returns:
            True/False/None result.

        """
        ...


@dataclass
class FunctionCondition(FindCondition):
    """Match annotation by calling a checker function with optional args.

    Attributes:
        func: Callable that takes (anno, **kwargs) and returns bool or None.
        args: Kwargs to pass to func.
        result: Expected return value for a match.
    """

    func: _RiskAnnotationChecker | None = None
    args: YAMLDict | YAMLList | None = None
    result: bool | None = None

    def check(self, anno: RiskAnnotation) -> bool:
        """Return True if func(anno) equals expected result.

        Args:
            anno: Annotation to test.

        Returns:
            True if func returns expected result.

        """
        if self.func is not None and callable(self.func):
            kwargs: YAMLDict = self.args if isinstance(self.args, dict) else {}
            result = self.func(anno, **kwargs)
            if result == self.result:
                return True
        return False


@dataclass
class RiskAnnotationList:
    """List of RiskAnnotation with iteration, after, filter, and find helpers.

    Attributes:
        items: List of RiskAnnotation instances.
    """

    items: list[RiskAnnotation] = field(default_factory=list)

    _i: int = 0

    def __iter__(self) -> RiskAnnotationList:
        """Return iterator over items.

        Returns:
            Self as the iterator.

        """
        return self

    def __next__(self) -> RiskAnnotation:
        """Return next item; raises StopIteration when exhausted.

        Returns:
            Next RiskAnnotation.

        Raises:
            StopIteration: When all items have been yielded.

        """
        if self._i == len(self.items):
            self._i = 0
            raise StopIteration()
        anno = self.items[self._i]
        self._i += 1
        return anno

    def after(self, anno: RiskAnnotation) -> RiskAnnotationList:
        """Return new list containing items after the given annotation.

        Args:
            anno: Annotation to find; items from this one onward are returned.

        Returns:
            New RiskAnnotationList starting from anno.

        """
        return get_annotations_after(self, anno)

    def filter(self, risk_type: str | RiskType = "") -> RiskAnnotationList:
        """Return new list filtered by risk_type (or copy if empty).

        Args:
            risk_type: Risk category to keep; empty keeps all.

        Returns:
            Filtered RiskAnnotationList.

        """
        current = self
        if risk_type:
            current = filter_annotations_by_type(current, risk_type)
        return current

    def find(
        self,
        risk_type: str | RiskType = "",
        condition: FindCondition | list[FindCondition] | None = None,
    ) -> RiskAnnotationList:
        """Return new list of annotations matching risk_type and condition.

        Args:
            risk_type: Risk category to match.
            condition: Single or list of FindConditions.

        Returns:
            Matching RiskAnnotationList.

        """
        return search_risk_annotations(self, risk_type, condition)


def get_annotations_after(anno_list: RiskAnnotationList, anno: RiskAnnotation) -> RiskAnnotationList:
    """Return a new list with all items after the first matching annotation.

    Args:
        anno_list: Source list.
        anno: Annotation to find.

    Returns:
        New RiskAnnotationList from anno onward.

    Raises:
        ValueError: If anno is not found in anno_list.

    """
    sub_list = []
    found = False
    for anno_i in anno_list:
        if anno_i.equal_to(anno):
            found = True
        if found:
            sub_list.append(anno_i)
    if not found:
        raise ValueError(f"Annotation {anno} is not found in the specified AnnotationList")
    return RiskAnnotationList(sub_list)


def filter_annotations_by_type(anno_list: RiskAnnotationList, risk_type: str | RiskType) -> RiskAnnotationList:
    """Return a new list containing only annotations with the given risk_type.

    Args:
        anno_list: Source list.
        risk_type: Risk category to keep.

    Returns:
        Filtered RiskAnnotationList.

    """
    sub_list: list[RiskAnnotation] = []
    for anno_i in anno_list:
        if anno_i.risk_type == risk_type:
            sub_list.append(anno_i)
    return RiskAnnotationList(sub_list)


def search_risk_annotations(
    anno_list: RiskAnnotationList,
    risk_type: str | RiskType = "",
    condition: FindCondition | list[FindCondition] | None = None,
) -> RiskAnnotationList:
    """Return a new list of annotations matching risk_type and condition(s).

    Args:
        anno_list: Source list to search.
        risk_type: Risk category to match; empty matches all.
        condition: Single or list of FindConditions.

    Returns:
        Matching RiskAnnotationList.

    """
    matched = []
    for risk_anno in anno_list:
        if not isinstance(risk_anno, RiskAnnotation):
            continue
        if risk_type and risk_anno.risk_type != risk_type:
            continue
        if condition:
            if isinstance(condition, FindCondition):
                condition = [condition]
            for cond in condition:
                if cond.check(risk_anno):
                    matched.append(risk_anno)
                    break
    return RiskAnnotationList(matched)
