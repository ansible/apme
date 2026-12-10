"""Module split from the original oversized source file."""

from __future__ import annotations

import re

from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression

from ._common import (
    _DEPRECATED_PLUS_RE,
    _MAX_EXPRESSION_LEN,
    _MAX_STATUS_EXPRESSION_LEN,
    _TEXT_TO_SPDX,
    _TROVE_TO_SPDX,
    CUSTOM_LICENSE_PREFIX,
)


def _collapse(value: str) -> str:
    """Collapse whitespace in a metadata value.

    Args:
        value: Raw metadata string.

    Returns:
        Single-space separated text with surrounding whitespace removed.
    """
    return " ".join(value.split()).strip()


def canonical_spdx(value: str) -> str:
    """Canonicalize an SPDX identifier or expression.

    Args:
        value: Candidate SPDX string, e.g. ``mit`` or ``Apache-2.0 OR MIT``.

    Returns:
        Canonical SPDX string (e.g. ``MIT``), or ``""`` when *value* is not a
        valid SPDX identifier/expression.
    """
    text = _collapse(value)
    if not text or len(text) > _MAX_EXPRESSION_LEN:
        return ""
    return _canonicalize(text)


def _canonicalize(text: str) -> str:
    """Canonicalize already-collapsed SPDX text, without a length bound.

    Deprecated ``X+`` identifiers are rewritten to their ``X-or-later``
    spelling: ``packaging`` keeps the deprecated spelling, and neither the
    open-source identifier set nor SBOM consumers recognise ``GPL-2.0+``.

    Args:
        text: Collapsed candidate expression.

    Returns:
        Canonical SPDX string, or ``""`` when *text* is not valid SPDX.
    """
    try:
        canonical = str(canonicalize_license_expression(text))
    except (InvalidLicenseExpression, ValueError):
        return ""
    return _normalize_or_later(canonical)


def _normalize_or_later(expression: str) -> str:
    """Rewrite deprecated ``X+`` identifiers as ``X-or-later``.

    ``LicenseRef-*`` values are left untouched: they are not SPDX license
    identifiers, so the ``+`` suffix carries no ``-or-later`` meaning.

    Args:
        expression: Canonical SPDX expression.

    Returns:
        Expression with every deprecated ``X+`` identifier normalized.
    """

    def replace(match: re.Match[str]) -> str:
        identifier = match.group(1)
        if identifier.startswith(CUSTOM_LICENSE_PREFIX):
            return match.group(0)
        return f"{identifier}-or-later"

    return _DEPRECATED_PLUS_RE.sub(replace, expression)


def _canonical_declared_expression(value: str) -> str:
    """Canonicalize a declared SPDX expression up to the classification bound.

    Used for the authoritative PEP 639 ``License-Expression`` field: a value
    that is a valid expression but longer than ``_MAX_EXPRESSION_LEN`` still
    describes the package's licensing, so discarding it would let the metadata
    fall back to a weaker source and hide a restricted component.

    Args:
        value: Declared ``License-Expression`` metadata value.

    Returns:
        Canonical SPDX expression, or ``""`` when unusable.
    """
    text = _collapse(value)
    if not text or len(text) > _MAX_STATUS_EXPRESSION_LEN:
        return ""
    return _canonicalize(text)


def is_spdx_id(value: str) -> bool:
    """Return whether *value* is a single SPDX identifier.

    A lone identifier contains no operators and no grouping parentheses.
    ``canonicalize_license_expression("(MIT)")`` keeps the parentheses, so a
    parenthesized value must not be reported as an identifier: consumers such
    as CycloneDX ``license.id`` only accept bare identifiers and would reject
    it.

    Args:
        value: SPDX candidate string.

    Returns:
        True when the value canonicalizes to a lone identifier (no operators,
        no grouping parentheses).
    """
    canonical = canonical_spdx(value)
    return bool(canonical) and not any(char in canonical for char in " ()")


def text_to_spdx(value: str) -> str:
    """Map a free-text license name to an SPDX identifier.

    Args:
        value: Free-text license name, e.g. ``"ISC License"``.

    Returns:
        SPDX identifier, or ``""`` when the text is not a recognized name.
    """
    key = _collapse(value).lower().rstrip(".")
    direct = _TEXT_TO_SPDX.get(key)
    if direct:
        return direct
    lowered = key.replace("  ", " ")
    for classifier, spdx_id in _TROVE_TO_SPDX.items():
        suffix = classifier.split(" :: ")[-1].lower()
        if lowered == suffix:
            return spdx_id
    return ""
