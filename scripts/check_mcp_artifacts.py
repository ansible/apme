"""Verify MCP bundle assets are present in built Python artifacts."""

from __future__ import annotations

import sys
import tarfile
import zipfile
from pathlib import Path

_WHEEL_SUFFIXES = (
    "share/apme/plugins/apme/plugin.json",
    "share/apme/plugins/apme/mcp.json",
    "share/apme/plugins/apme/skills/apme-scan-review/SKILL.md",
)
_SDIST_SUFFIXES = (
    "plugins/apme/plugin.json",
    "plugins/apme/mcp.json",
    "plugins/apme/skills/apme-scan-review/SKILL.md",
)


def _check_names(artifact: Path) -> set[str]:
    """Return member names from one wheel or source archive.

    Args:
        artifact: Wheel or source archive to inspect.

    Returns:
        Member names contained in ``artifact``.

    Raises:
        ValueError: If ``artifact`` is not a supported archive type.
    """
    if artifact.suffix == ".whl":
        with zipfile.ZipFile(artifact) as archive:
            return set(archive.namelist())
    if artifact.name.endswith(".tar.gz"):
        with tarfile.open(artifact, "r:gz") as archive:
            return {member.name for member in archive.getmembers()}
    raise ValueError(f"unsupported artifact: {artifact}")


def main() -> int:
    """Validate wheel and source distribution contents.

    Returns:
        Zero after all required assets are present.

    Raises:
        SystemExit: If the artifact directory or archive contents are invalid.
    """
    artifact_dir = Path(sys.argv[1]) if len(sys.argv) == 2 else Path("dist")
    artifacts = sorted(artifact_dir.glob("*.whl")) + sorted(artifact_dir.glob("*.tar.gz"))
    if len(artifacts) != 2:
        raise SystemExit(f"expected one wheel and one sdist in {artifact_dir}, found {artifacts}")

    for artifact in artifacts:
        names = _check_names(artifact)
        required = _WHEEL_SUFFIXES if artifact.suffix == ".whl" else _SDIST_SUFFIXES
        missing = [suffix for suffix in required if not any(name.endswith(suffix) for name in names)]
        if missing:
            raise SystemExit(f"{artifact.name} missing MCP assets: {missing}")
        print(f"{artifact.name}: MCP assets present")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
