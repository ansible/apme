"""Repository labels recorded from the artifact the resolver downloaded."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

COLLECTION_REPOSITORY_FILE = "apme-collection-repository.json"
_REPO_NAME = re.compile(r"[A-Za-z0-9_-]{1,96}\Z")
_DOWNLOAD = re.compile(r"^Downloading (https?://\S+) to .+$", re.MULTILINE)
_HUB_REPO = re.compile(r"/(?:api/(?:galaxy|automation-hub)/(?:v3/plugin/ansible/)?content|pulp/content)/([^/]+)(?:/|$)")
_STANDARD_REPOSITORIES = {"certified", "validated", "community"}


def repository_label(value: object) -> str:
    """Normalize a repository name for display.

    Args:
        value: Repository metadata from the resolver or installed wheel.

    Returns:
        A printable name, or an empty string for unrecognized metadata.
    """
    if not isinstance(value, str) or not _REPO_NAME.fullmatch(value):
        return ""
    name = value.lower().replace("_", "-")
    return {"rh-certified": "certified", "rh-validated": "validated"}.get(name, value)


def downloaded_repositories(log: str, servers: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Match Ansible's download records to local tarball basenames.

    Only repository labels are returned. Raw artifact URLs can contain signed
    query parameters and must stay in the subprocess output.

    Args:
        log: Standard output from ansible-galaxy collection download.
        servers: Configured resolver server names and their API URLs.

    Returns:
        Repository labels keyed by unambiguously matched tarball basenames.
    """
    configured = tuple(servers)
    by_tarball: dict[str, set[str]] = {}
    for match in _DOWNLOAD.finditer(log):
        try:
            url = urlsplit(match[1])
            port = url.port or (443 if url.scheme == "https" else 80)
        except ValueError:
            continue
        basename = unquote(PurePosixPath(url.path).name)
        if "/" in basename or not basename.endswith(".tar.gz"):
            continue
        if url.hostname == "galaxy.ansible.com":
            by_tarball.setdefault(basename, set()).add("community")
            continue
        label = ""
        matches: dict[int, set[str]] = {}
        download_repo = _HUB_REPO.search(url.path)
        for name, configured_url in configured:
            try:
                server = urlsplit(configured_url)
                server_port = server.port or (443 if server.scheme == "https" else 80)
            except ValueError:
                continue
            if (url.scheme, url.hostname, port) != (server.scheme, server.hostname, server_port):
                continue
            prefix = server.path.rstrip("/") + "/"
            repo = _HUB_REPO.search(prefix)
            if url.path.startswith(prefix) or (repo and download_repo and repo[1] == download_repo[1]):
                label = repository_label(name)
                if repo and label.lower() not in _STANDARD_REPOSITORIES:
                    label = repository_label(unquote(repo[1]))
                matches.setdefault(len(prefix), set()).add(label)
        if matches:
            longest = matches[max(matches)]
            label = next(iter(longest)) if len(longest) == 1 else ""
        by_tarball.setdefault(basename, set()).add(label)
    return {name: next(iter(labels)) for name, labels in by_tarball.items() if len(labels) == 1 and "" not in labels}
