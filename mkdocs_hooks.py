"""MkDocs hook: rewrite relative links that escape ``docs/`` to GitHub URLs.

Docs under ``docs/`` link to repository files outside the docs directory
(``../../.sdlc/adrs/…``, ``../../AGENTS.md``, ``deploy/…``). Those targets
are not part of the published site, and MkDocs strict validation would flag
them as broken relative links. This hook rewrites them to absolute
``github.com/ansible/apme/blob/main/…`` URLs at build time so they work both
from the published site and stay untouched in the repository (where the
original relative links are correct).

Links that resolve inside ``docs/`` are left alone for normal MkDocs
processing and validation.
"""

from __future__ import annotations

import os
import re
from urllib.parse import unquote

GITHUB_BLOB_BASE = "https://github.com/ansible/apme/blob/main/"

# Markdown links/images: [text](url "title")
_MD_LINK_RE = re.compile(r"(?P<prefix>!?\[[^\]]*\]\(\s*)(?P<url>[^)\s]+)(?P<suffix>\s*(?:\"[^\"]*\")?\s*\))")
# HTML attributes: href="…" / src="…"
_HTML_ATTR_RE = re.compile(
    r"(?P<prefix>(?:href|src)\s*=\s*[\"']\s*)(?P<url>[^\"'\s]+)(?P<suffix>[\"'])",
    re.IGNORECASE,
)

_EXTERNAL_SCHEME_PREFIXES = ("http://", "https://", "mailto:", "//")


def _normalize_repo_path(base_dir: str, target: str) -> str | None:
    """Resolve ``target`` relative to a page in ``docs/<base_dir>/``.

    Returns the repo-rooted path, or ``None`` if the link escapes the
    repository root (give up and leave it alone).
    """
    segments = ["docs", *base_dir.split("/")] if base_dir else ["docs"]
    for part in unquote(target).split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not segments:
                return None
            segments.pop()
        else:
            segments.append(part)
    if not segments:
        return None
    return "/".join(segments)


def _rewrite_url(url: str, base_dir: str) -> str:
    if url.startswith("#") or url.startswith(_EXTERNAL_SCHEME_PREFIXES):
        return url
    path, sep, anchor = url.partition("#")
    if path == "":
        return url
    if url.startswith("/"):
        # Repo-root-absolute link (GitHub style, e.g. /CONTRIBUTING.md).
        # Rewrite it to a GitHub URL when it names a real repo file outside
        # docs/; otherwise leave it for MkDocs to warn about.
        repo_path = path.lstrip("/")
        if not repo_path.startswith("docs/") and os.path.isfile(repo_path):
            return f"{GITHUB_BLOB_BASE}{repo_path}{sep}{anchor}"
        return url
    repo_path = _normalize_repo_path(base_dir, path)
    if repo_path is None or repo_path.startswith("docs/"):
        # Inside docs/ (or unresolvable) — leave for normal MkDocs handling.
        return url
    return f"{GITHUB_BLOB_BASE}{repo_path}{sep}{anchor}"


def _rewrite_match(match: re.Match[str], base_dir: str) -> str:
    return match.group("prefix") + _rewrite_url(match.group("url"), base_dir) + match.group("suffix")


def on_page_markdown(markdown: str, *, page, config, files) -> str:
    """Rewrite out-of-docs relative links to absolute GitHub URLs."""
    # src_uri is docs-relative, e.g. 'guides/CLI.md' → base dir 'guides'.
    base_dir = page.file.src_uri.rpartition("/")[0]
    markdown = _MD_LINK_RE.sub(lambda m: _rewrite_match(m, base_dir), markdown)
    markdown = _HTML_ATTR_RE.sub(lambda m: _rewrite_match(m, base_dir), markdown)
    return markdown
