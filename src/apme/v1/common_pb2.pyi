"""Stub for generated common_pb2 (proto types)."""

from collections.abc import Iterable

class Violation:
    rule_id: str
    severity: int
    message: str
    file: str
    path: str
    line: int
    line_range: LineRange
    remediation_class: int
    remediation_resolution: int
    metadata: dict[str, str]
    scope: int
    source: str
    snippet: str
    node_id: str
    affected_children: int
    original_yaml: str
    fixed_yaml: str
    co_fixes: list[str]
    node_line_start: int
    node_type: str
    def __init__(self, **kwargs: object) -> None: ...
    def HasField(self, name: str) -> bool: ...
    def CopyFrom(self, other: Violation) -> None: ...
    def ByteSize(self) -> int: ...

class LineRange:
    start: int
    end: int
    def __init__(self, **kwargs: object) -> None: ...
    def CopyFrom(self, other: LineRange) -> None: ...

class File:
    path: str
    content: bytes
    def __init__(self, *, path: str = "", content: bytes = b"", **kwargs: object) -> None: ...

class HealthRequest:
    def __init__(self) -> None: ...

class HealthResponse:
    status: str
    downstream: list[ServiceHealth]
    def __init__(self, *, status: str = "", **kwargs: object) -> None: ...

class ServiceHealth:
    name: str
    status: str
    address: str
    def __init__(self, *, name: str = "", status: str = "", address: str = "", **kwargs: object) -> None: ...

class ScanSummary:
    total: int
    auto_fixable: int
    ai_candidate: int
    manual_review: int
    by_resolution: dict[str, int]
    def __init__(self, **kwargs: object) -> None: ...
    def CopyFrom(self, other: ScanSummary) -> None: ...

class RuleTiming:
    rule_id: str
    elapsed_ms: float
    violations: int
    def __init__(
        self, *, rule_id: str = "", elapsed_ms: float = 0.0, violations: int = 0, **kwargs: object
    ) -> None: ...

class ValidatorDiagnostics:
    validator_name: str
    request_id: str
    total_ms: float
    files_received: int
    violations_found: int
    rule_timings: list[RuleTiming]
    metadata: dict[str, str]
    def __init__(self, **kwargs: object) -> None: ...

class GalaxyServerDef:
    name: str
    url: str
    token: str
    auth_url: str
    validate_certs: bool
    def __init__(
        self,
        *,
        name: str = "",
        url: str = "",
        token: str = "",
        auth_url: str = "",
        validate_certs: bool | None = None,
        **kwargs: object,
    ) -> None: ...
    def SerializeToString(self) -> bytes: ...
    def ParseFromString(self, data: bytes) -> int: ...
    def HasField(self, name: str) -> bool: ...

# Severity enum constants (ADR-043)
SEVERITY_UNSPECIFIED: int
SEVERITY_INFO: int
SEVERITY_LOW: int
SEVERITY_MEDIUM: int
SEVERITY_HIGH: int
SEVERITY_ERROR: int
SEVERITY_CRITICAL: int

# Log level enum constants (ADR-033)
LOG_LEVEL_UNSPECIFIED: int
DEBUG: int
INFO: int
WARNING: int
ERROR: int

class ProgressUpdate:
    message: str
    phase: str
    progress: float
    level: int
    budget_seconds: int
    ai_completed: int
    ai_total: int
    operation_generation: int
    def __init__(self, **kwargs: object) -> None: ...
    def ByteSize(self) -> int: ...

class CollectionRef:
    fqcn: str
    version: str
    source: str
    license: str
    supplier: str
    repository: str
    def __init__(
        self,
        *,
        fqcn: str = "",
        version: str = "",
        source: str = "",
        license: str = "",
        supplier: str = "",
        repository: str = "",
        **kwargs: object,
    ) -> None: ...

class PythonPackageRef:
    name: str
    version: str
    license: str
    supplier: str
    def __init__(
        self, *, name: str = "", version: str = "", license: str = "", supplier: str = "", **kwargs: object
    ) -> None: ...

class ProjectManifest:
    ansible_core_version: str
    collections: list[CollectionRef]
    python_packages: list[PythonPackageRef]
    requirements_files: list[str]
    dependency_tree: str
    def __init__(
        self,
        *,
        ansible_core_version: str = "",
        collections: Iterable[CollectionRef] | None = ...,
        python_packages: Iterable[PythonPackageRef] | None = ...,
        requirements_files: Iterable[str] | None = ...,
        dependency_tree: str = "",
        **kwargs: object,
    ) -> None: ...
    def ByteSize(self) -> int: ...
    def CopyFrom(self, other: ProjectManifest) -> None: ...
