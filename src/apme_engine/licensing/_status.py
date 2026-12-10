"""Module split from the original oversized source file."""

from __future__ import annotations

from ._common import (
    _COMPOUND_TOKEN_RE,
    _EXPRESSION_OPERATORS,
    _EXPRESSION_TOKEN_RE,
    _LICENSE_FILE_NAME_RE,
    _LIST_JOIN_RE,
    _MAX_CANONICAL_EXPRESSION_LEN,
    _MAX_COMPOUND_NAME_LEN,
    _MAX_NAME_LEN,
    _NON_OPEN_SOURCE_IDS,
    _OPEN_SOURCE_HINT_RE,
    _OPEN_SOURCE_IDS,
    _OSI_CLASSIFIER_PREFIX,
    OPEN_SOURCE,
    PROPRIETARY,
    UNKNOWN,
    LicenseStatus,
)
from ._spdx import (
    _canonicalize,
    _collapse,
    canonical_spdx,
    text_to_spdx,
)
from ._text import (
    _has_proprietary_marker,
    detect_license_text,
)


def classify_license(value: str) -> LicenseStatus:
    """Classify a license value for the legal-risk indicator in the UI.

    Only positive evidence produces ``"proprietary"``: a known non-open-source
    SPDX identifier, a ``LicenseRef-`` reference, or a restrictive marker in a
    value short enough to be a license *name*.  Restrictive markers are checked
    before name mapping and body detection so an explicit restriction survives
    (``Commercial Apache License version 2.0`` is not ``Apache-2.0``), and
    open-source hints must match whole words so ``Limited Use License`` does not
    classify as open source through the ``mit`` in "Limited".  A value mixing
    several licenses is decided by evaluating each operand, never by one
    matching name, so a restricted component cannot be hidden behind an
    open-source sibling — including when the value is too long to canonicalize
    as an SPDX expression.  A bare file name (``MIT.txt``) is display text, not
    a declaration, so it stays unknown rather than matching the ``mit`` hint.
    Unrecognized values stay ``"unknown"`` — neutral, never red.

    Args:
        value: Stored license string (SPDX id/expression, free text, or empty).

    Returns:
        ``"open-source"`` when every required component is a known open-source
        license, ``"proprietary"`` when the value is positively non-open-source,
        and ``"unknown"`` otherwise (missing or unrecognized).
    """
    text = _collapse(value)
    if not text:
        return UNKNOWN
    lowered = text.lower()

    # A declared reference such as `LicenseRef-Acme.EULA` looks like a file
    # name, so SPDX identity is decided first and the file-name check only
    # applies to values that are not an expression.
    if len(text) <= _MAX_CANONICAL_EXPRESSION_LEN:
        canonical = _canonicalize(text)
        if canonical:
            return _classify_expression(canonical)
    if _LICENSE_FILE_NAME_RE.match(text):
        return UNKNOWN

    if _has_proprietary_marker(text):
        return PROPRIETARY
    if lowered.startswith(_OSI_CLASSIFIER_PREFIX):
        return OPEN_SOURCE
    if text_to_spdx(text):
        return OPEN_SOURCE
    if _is_compound_name(text):
        return _classify_compound(text)
    if detect_license_text(text):
        return OPEN_SOURCE
    if _OPEN_SOURCE_HINT_RE.search(lowered):
        return OPEN_SOURCE
    return UNKNOWN


def _is_compound_name(text: str) -> bool:
    """Return whether a value names several licenses and is not plain prose.

    Only short values are considered: a license *body* is long and mentions
    "and"/"or" throughout, so splitting it into operands would discard the
    signature the body detector recognises.

    Args:
        text: Collapsed license value.

    Returns:
        True when the value is short enough to be a license name and contains
        an operator or grouping token.
    """
    if _LIST_JOIN_RE.search(text):
        operands = [operand for operand in _LIST_JOIN_RE.split(text) if operand.strip()]
        return len(operands) > 1 and all(len(operand) <= _MAX_NAME_LEN for operand in operands)
    return len(text) <= _MAX_COMPOUND_NAME_LEN and bool(_COMPOUND_TOKEN_RE.search(text))


def _classify_compound(text: str) -> LicenseStatus:
    """Classify a value that names several licenses without being valid SPDX.

    Structure cannot be trusted for such a value (it is not parseable as an
    expression), so the verdict is conservative: a restricted operand makes the
    whole value ``proprietary`` — positive evidence that legal review is
    needed — and ``open-source`` requires every operand to stand on its own.
    One recognised name must never decide the value, which would hide a
    restricted sibling such as ``LicenseRef-MIT``.

    Args:
        text: Collapsed compound license value.

    Returns:
        Status of the compound value.
    """
    operands = [part.strip(" ,;:") for part in _COMPOUND_TOKEN_RE.split(text)]
    meaningful = [part for part in operands if part]
    if not meaningful:
        return UNKNOWN
    statuses = [_operand_status(part) for part in meaningful]
    if PROPRIETARY in statuses:
        return PROPRIETARY
    if all(status == OPEN_SOURCE for status in statuses):
        return OPEN_SOURCE
    return UNKNOWN


def _operand_status(text: str) -> LicenseStatus:
    """Classify a single operand of a compound value.

    SPDX identity is resolved before free-text hints, so ``LicenseRef-MIT``
    stays a custom reference requiring legal review instead of matching the
    ``MIT`` hint.

    Args:
        text: One operand, e.g. ``MIT``, ``Apache License, Version 2.0``, or
            ``LicenseRef-MIT``.

    Returns:
        Status of the operand.
    """
    canonical = canonical_spdx(text)
    if canonical:
        return _classify_expression(canonical)
    if _is_non_open_source_id(text):
        return PROPRIETARY
    if _has_proprietary_marker(text):
        return PROPRIETARY
    if text_to_spdx(text) or detect_license_text(text):
        return OPEN_SOURCE
    if _OPEN_SOURCE_HINT_RE.search(text.lower()):
        return OPEN_SOURCE
    return UNKNOWN


def _classify_expression(expression: str) -> LicenseStatus:
    """Classify a canonical SPDX expression.

    The expression is evaluated as a tree so operators apply within their own
    branch (``AND`` binds tighter than ``OR``): ``MIT OR (Apache-2.0 AND
    SSPL-1.0)`` is open source because the open-source alternative is usable,
    while ``Apache-2.0 AND SSPL-1.0`` is proprietary.

    Args:
        expression: Canonical SPDX expression.

    Returns:
        License status for the expression.
    """
    tokens = _EXPRESSION_TOKEN_RE.findall(expression)
    if not tokens:
        return UNKNOWN
    try:
        status, _ = _evaluate_or(tokens, 0)
    except (IndexError, RecursionError):
        return UNKNOWN
    return status


def _evaluate_or(tokens: list[str], position: int) -> tuple[LicenseStatus, int]:
    """Evaluate an ``OR`` level of an SPDX expression.

    Args:
        tokens: Expression tokens.
        position: Index of the first token of this level.

    Returns:
        Status of the level and the index after it.
    """
    status, position = _evaluate_and(tokens, position)
    while position < len(tokens) and tokens[position] == "OR":
        right, position = _evaluate_and(tokens, position + 1)
        status = _combine_or(status, right)
    return status, position


def _evaluate_and(tokens: list[str], position: int) -> tuple[LicenseStatus, int]:
    """Evaluate an ``AND`` level of an SPDX expression.

    Args:
        tokens: Expression tokens.
        position: Index of the first token of this level.

    Returns:
        Status of the level and the index after it.
    """
    status, position = _evaluate_operand(tokens, position)
    while position < len(tokens) and tokens[position] == "AND":
        right, position = _evaluate_operand(tokens, position + 1)
        status = _combine_and(status, right)
    return status, position


def _evaluate_operand(tokens: list[str], position: int) -> tuple[LicenseStatus, int]:
    """Evaluate one identifier, parenthesized group, or exception.

    Args:
        tokens: Expression tokens.
        position: Index of the operand.

    Returns:
        Status of the operand and the index after it.
    """
    if position >= len(tokens):
        return UNKNOWN, position
    token = tokens[position]
    if token == "(":
        status, position = _evaluate_or(tokens, position + 1)
        if position < len(tokens) and tokens[position] == ")":
            position += 1
    elif token in _EXPRESSION_OPERATORS or token == ")":
        return UNKNOWN, position + 1
    else:
        status = _identifier_status(token)
        position += 1
    if position < len(tokens) and tokens[position] == "WITH":
        position += 2
    return status, position


def _combine_or(left: LicenseStatus, right: LicenseStatus) -> LicenseStatus:
    """Combine alternatives: open source as soon as one branch is.

    Args:
        left: Status of the left branch.
        right: Status of the right branch.

    Returns:
        Combined status.
    """
    if OPEN_SOURCE in (left, right):
        return OPEN_SOURCE
    if PROPRIETARY in (left, right):
        return PROPRIETARY
    return UNKNOWN


def _combine_and(left: LicenseStatus, right: LicenseStatus) -> LicenseStatus:
    """Combine required components: proprietary if any one is.

    Args:
        left: Status of the left component.
        right: Status of the right component.

    Returns:
        Combined status.  Open source only when both sides are known open
        source; an unclassified required component keeps the result neutral.
    """
    if PROPRIETARY in (left, right):
        return PROPRIETARY
    if left == OPEN_SOURCE and right == OPEN_SOURCE:
        return OPEN_SOURCE
    return UNKNOWN


def _identifier_status(spdx_id: str) -> LicenseStatus:
    """Classify a single SPDX identifier.

    Args:
        spdx_id: SPDX identifier or ``LicenseRef-`` reference.

    Returns:
        Status of the identifier.
    """
    if spdx_id in _OPEN_SOURCE_IDS:
        return OPEN_SOURCE
    if _is_non_open_source_id(spdx_id):
        return PROPRIETARY
    return UNKNOWN


def _is_non_open_source_id(spdx_id: str) -> bool:
    """Return whether an SPDX identifier is a known non-open-source license.

    Args:
        spdx_id: SPDX identifier.

    Returns:
        True for known proprietary/source-available licenses and for custom
        ``LicenseRef-`` references (which always need legal review).
    """
    return spdx_id in _NON_OPEN_SOURCE_IDS or spdx_id.startswith("LicenseRef-")
