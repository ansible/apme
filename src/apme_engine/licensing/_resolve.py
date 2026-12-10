"""Module split from the original oversized source file."""

from __future__ import annotations

from ._collection import (
    _license_body_value,
)
from ._common import (
    _MAX_NAME_LEN,
)
from ._spdx import (
    _canonical_declared_expression,
    _collapse,
    canonical_spdx,
    text_to_spdx,
)
from ._status import (
    _is_compound_name,
)
from ._text import (
    _has_proprietary_marker,
    _looks_like_license_body,
    detect_license_text,
    license_from_classifiers,
)


def resolve_license(
    *,
    expression: str = "",
    text: str = "",
    classifiers: object = (),
) -> str:
    """Resolve the best available license value from package metadata.

    Preference order: ``License-Expression`` (PEP 639), a ``License`` value
    that already is an SPDX identifier, a short license *name* carrying a
    restrictive marker (``Commercial License``) which is preserved verbatim so
    the reader still sees the restriction, a recognized free-text license
    name, a recognized license body, then Trove classifiers.  Unrecognized
    short free text is preserved as a license *name* so it can still be
    displayed.

    Both SPDX fields are canonicalized up to ``_MAX_STATUS_EXPRESSION_LEN``
    rather than the smaller storage bound: dropping a long but valid
    declaration would fall through to a weaker source (for example a permissive
    Trove classifier) and hide a restricted component such as ``AND
    SSPL-1.0``.  A ``License`` value that reads like a license body is still
    detected as a body instead of being parsed as an expression.

    Args:
        expression: ``License-Expression`` metadata value.
        text: ``License`` metadata value (may be a full license body).
        classifiers: ``Classifier`` values from package metadata.

    Returns:
        SPDX identifier/expression, free-text license name, or ``""``.
    """
    canonical = _canonical_declared_expression(expression)
    if canonical:
        return canonical
    canonical = canonical_spdx(text)
    if canonical:
        return canonical
    clean = _collapse(text)
    if _has_proprietary_marker(clean):
        return clean
    if not _looks_like_license_body(clean):
        declared = _canonical_declared_expression(clean)
        if declared:
            return declared
    mapped = text_to_spdx(clean)
    if mapped:
        return mapped
    # A value naming several licenses is kept whole: name/body detection would
    # match the first recognizable license and drop a restricted sibling
    # (`Apache License version 2.0 AND SSPL-1.0` is not `Apache-2.0`).
    if _is_compound_name(clean):
        return clean
    detected = detect_license_text(clean)
    if detected:
        return _license_body_value(clean, detected)
    from_classifier = license_from_classifiers(classifiers)
    if from_classifier:
        return from_classifier
    if clean and len(clean) <= _MAX_NAME_LEN and not _looks_like_license_body(clean):
        return clean
    return ""
