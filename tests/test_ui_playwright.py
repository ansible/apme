"""Playwright smoke tests for the default RHDH Local APME experience.

Run with ``tox -e up`` followed by ``tox -e ui``. The separate
``tox -e ui-native`` environment retains checks for the retired native host.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

pytest.importorskip("pytest_playwright", reason="pytest-playwright not installed")

if TYPE_CHECKING:
    from playwright.sync_api import Page

from playwright.sync_api import expect  # noqa: E402

pytestmark = pytest.mark.ui

_BASE = os.environ.get("APME_UI_URL", "http://localhost:8081").rstrip("/")
_FIXTURE_URL = os.environ.get("APME_UI_FIXTURE_URL")
_FIXTURE_PROVIDER = os.environ.get("APME_UI_FIXTURE_PROVIDER")


@pytest.fixture()  # type: ignore[untyped-decorator]
def local_app(page: Page) -> Page:
    """Open Local and wait for its APME sidebar.

    Args:
        page: Playwright page fixture.

    Returns:
        Page positioned on the Local Projects route.
    """
    page.goto(_BASE, wait_until="domcontentloaded")
    brand = page.get_by_role("link", name="APME", exact=True)
    guest_sign_in = page.get_by_role("button", name=re.compile(r"^(?:Enter|.*guest.*)$", re.I))
    expect(brand.or_(guest_sign_in).first).to_be_visible(timeout=20_000)
    if guest_sign_in.is_visible():
        guest_sign_in.click()
    expect(brand).to_be_visible(timeout=20_000)
    expect(page.locator("#apme-local-sections")).to_be_visible()
    return page


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("label", "path"),
    [
        ("Projects", "/"),
        ("Rules", "/apme/rules"),
        ("Health", "/apme/health"),
        ("Paste / upload", "/apme/upload"),
        ("Settings", "/apme/settings"),
    ],
)
def test_local_apme_sections_navigate(
    local_app: Page,
    label: str,
    path: str,
) -> None:
    """Each APME sidebar entry opens its Local page.

    Args:
        local_app: Page positioned on the Local Projects route.
        label: Visible APME sidebar label.
        path: Expected application path.
    """
    local_app.locator("#apme-local-sections").get_by_role("link", name=label, exact=True).click()
    expect(local_app).to_have_url(f"{_BASE}{path}")
    expect(local_app.locator(".apme-page")).to_be_visible()


def test_brand_link_returns_to_projects(local_app: Page) -> None:
    """The APME brand link returns to Projects from a nested section.

    Args:
        local_app: Page positioned on the Local Projects route.
    """
    local_app.goto(f"{_BASE}/apme/settings", wait_until="domcontentloaded")
    local_app.get_by_role("link", name="APME", exact=True).click()
    expect(local_app).to_have_url(f"{_BASE}/")
    expect(local_app.locator(".apme-page")).to_be_visible()


def test_local_uploads_are_enabled(local_app: Page) -> None:
    """Local exposes the upload controls enabled by its host configuration.

    Args:
        local_app: Page positioned on the Local Projects route.
    """
    local_app.goto(f"{_BASE}/apme/upload", wait_until="domcontentloaded")
    expect(local_app.get_by_label("Paste Ansible content")).to_be_visible()
    expect(local_app.get_by_text("Select files", exact=True)).to_be_visible()
    expect(
        local_app.get_by_text("Uploads are unavailable for this account.", exact=True),
    ).to_have_count(0)


def test_local_theme_selector_switches_variants(local_app: Page) -> None:
    """The Local sidebar theme selector applies light and dark variants.

    Args:
        local_app: Page positioned on the Local Projects route.
    """
    theme = local_app.get_by_label("Color theme")
    expect(theme).to_be_visible()
    root = local_app.locator("html")
    table = local_app.locator(".apme-table-scroll")
    expect(table).to_be_visible()
    table_colors: set[str] = set()
    # Each selected mode is checked against the opposing system preference: the
    # host theme, not prefers-color-scheme, must supply the inherited scheme
    # that light-dark() workflow colors resolve against.
    for mode, system in (("light", "dark"), ("dark", "light")):
        local_app.emulate_media(color_scheme=system)
        theme.select_option(mode)
        expect(root).to_have_attribute("data-theme-mode", mode)
        expect(root).to_have_css("color-scheme", mode)
        table_colors.add(table.evaluate("element => getComputedStyle(element).backgroundColor"))
    assert len(table_colors) == 2


@pytest.mark.skipif(  # type: ignore[untyped-decorator]
    not _FIXTURE_URL, reason="Set APME_UI_FIXTURE_URL to a disposable rollout Git fixture"
)
@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("branch", "rule"), [("standalone-clean", "L067"), ("standalone-finding", "M001")]
)
def test_local_fixture_check(local_app: Page, branch: str, rule: str) -> None:
    """Register or reopen each fixture branch and check it through the live Gateway.

    Args:
        local_app: Page positioned on the Local Projects route.
        branch: Disposable fixture branch to scan.
        rule: Expected finding on the fixture branch.
    """
    assert _FIXTURE_URL is not None
    name = f"UI rollout {branch}"
    project = local_app.get_by_role("button", name=name, exact=True)
    add = local_app.get_by_role("button", name="Add repository", exact=True)
    expect(add).to_be_visible()
    expect(local_app.get_by_text(re.compile(r"^\d+ (?:available )?repositories$"))).to_be_visible(timeout=30_000)
    if not project.is_visible():
        add.click()
        dialog = local_app.get_by_role("dialog")
        dialog.get_by_label("Repository URL").fill(_FIXTURE_URL)
        dialog.get_by_label("Project name").fill(name)
        dialog.get_by_role("textbox", name=re.compile(r"^Branch")).fill(branch)
        if _FIXTURE_PROVIDER:
            providers = {"github": "GitHub", "gitlab": "GitLab", "bitbucket": "Bitbucket"}
            assert _FIXTURE_PROVIDER in providers, "Set APME_UI_FIXTURE_PROVIDER to github, gitlab, or bitbucket"
            dialog.get_by_label("SCM provider (optional)").click()
            provider_label = providers[_FIXTURE_PROVIDER]
            local_app.get_by_role("option", name=provider_label, exact=True).click()
        dialog.get_by_role("button", name="Add repository", exact=True).click()
        expect(dialog).to_have_count(0)

    local_app.goto(_BASE, wait_until="domcontentloaded")
    expect(project).to_be_visible(timeout=30_000)
    project.click()
    resume = local_app.get_by_role("button", name="Resume workflow", exact=True)
    check = local_app.get_by_role("button", name="Check repository", exact=True)
    expect(resume.or_(check).first).to_be_visible()
    completed = local_app.get_by_text("A workflow is available to resume (completed)", exact=False)
    (resume if resume.is_visible() and not completed.is_visible() else check).click()
    expect(local_app.get_by_text(re.compile(rf"\b{rule}\b")).first).to_be_visible(timeout=90_000)
    if branch.endswith("-clean"):
        expect(local_app.get_by_text(re.compile(r"\bM001\b"))).to_have_count(0)

    evidence = os.environ.get("APME_UI_EVIDENCE_DIR")
    if evidence:
        local_app.screenshot(path=Path(evidence) / f"{branch}-findings.png", full_page=True)
