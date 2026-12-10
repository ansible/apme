"""Module split from the original oversized source file."""

from __future__ import annotations

from ._common import (
    _MAX_MARKER_LEN,
    _PROPRIETARY_MARKERS,
    _TITLE_WINDOW,
    _TROVE_TO_SPDX,
)
from ._spdx import (
    _collapse,
)


def detect_license_text(body: str) -> str:
    """Identify a license from the body of a license file.

    Used for collections that ship only ``license_file`` / ``LICENSES/``
    (REUSE style) instead of a ``license`` list in ``MANIFEST.json``.

    The GNU family is matched on its *title* near the start of the document,
    never on mentions further down: the GPLv3 text names the Affero GPL in
    section 13, so a body-wide search reports a GPLv3 ``COPYING`` as
    ``AGPL-3.0-or-later``.  For the same reason the ``-or-later`` variant is
    only returned when the grant is stated in that title window; the "any
    later version" sentence in the "How to Apply" appendix is template text
    and says nothing about the licensed work.  A bare license body therefore
    yields the ``-only`` variant.

    Args:
        body: Contents of the license file (or a long ``License`` value).

    Returns:
        SPDX identifier, or ``""`` when the body is not recognized.
    """
    text = _collapse(body)
    if not text:
        return ""
    lowered = text.lower()
    title = lowered[:_TITLE_WINDOW]
    later = "any later version" in title

    if "gnu affero general public license" in title:
        if "version 3" in title:
            return "AGPL-3.0-or-later" if later else "AGPL-3.0-only"
        return ""
    if "gnu lesser general public license" in title:
        if "version 3" in title:
            return "LGPL-3.0-or-later" if later else "LGPL-3.0-only"
        if "version 2.1" in title:
            return "LGPL-2.1-or-later" if later else "LGPL-2.1-only"
        if "version 2" in title:
            return "LGPL-2.0-or-later" if later else "LGPL-2.0-only"
        return ""
    if "gnu general public license" in title:
        if "version 3" in title:
            return "GPL-3.0-or-later" if later else "GPL-3.0-only"
        if "version 2" in title:
            return "GPL-2.0-or-later" if later else "GPL-2.0-only"
        return ""
    if "apache license" in lowered and "version 2.0" in lowered:
        return "Apache-2.0"
    if "mozilla public license" in lowered and "2.0" in lowered:
        return "MPL-2.0"
    if "eclipse public license" in lowered and "2.0" in lowered:
        return "EPL-2.0"
    if "boost software license" in lowered:
        return "BSL-1.0"
    if "permission is hereby granted, free of charge" in lowered:
        return "MIT"
    if "permission to use, copy, modify, and/or distribute" in lowered:
        return "ISC"
    if "redistribution and use in source and binary forms" in lowered:
        if "neither the name" in lowered:
            return "BSD-3-Clause"
        return "BSD-2-Clause"
    if "python software foundation license" in lowered:
        return "PSF-2.0"
    if "this is free and unencumbered software released into the public domain" in lowered:
        return "Unlicense"
    return ""


def license_from_classifiers(classifiers: object) -> str:
    """Map Trove license classifiers to an SPDX expression or license name.

    Classifiers without an unambiguous SPDX id (``BSD License``,
    ``Other/Proprietary License``) are reported by their human-readable name so
    the dependency still shows *a* license: dropping them left packages such
    as Jinja2 at "Not recorded", and discarded the standard
    ``License :: Other/Proprietary License`` marker that identifies a
    closed-source package.

    Args:
        classifiers: Iterable of ``Classifier:`` values from package metadata.

    Returns:
        SPDX identifier or ``OR``-joined expression, a comma-separated list of
        license names, or ``""`` when the package declares no license.
    """
    if not isinstance(classifiers, (list, tuple)):
        return ""
    ids: list[str] = []
    names: list[str] = []
    for classifier in classifiers:
        if not isinstance(classifier, str):
            continue
        clean = _collapse(classifier)
        mapped = _TROVE_TO_SPDX.get(clean)
        if mapped:
            if mapped not in ids:
                ids.append(mapped)
            continue
        if not clean.lower().startswith("license ::"):
            continue
        name = clean.split(" :: ")[-1].strip()
        if name and name.lower() != "unknown" and name not in names:
            names.append(name)
    if ids:
        return " OR ".join(ids)
    return ", ".join(names)


def _looks_like_license_body(value: str) -> bool:
    """Return whether *value* reads like a license body rather than a name.

    Args:
        value: Collapsed metadata text.

    Returns:
        True when the text starts like a license grant or copyright notice.
    """
    lowered = value.lower()
    return lowered.startswith(("copyright", "permission is hereby", "redistribution and use", "this program"))


def _has_proprietary_marker(value: str) -> bool:
    """Return whether a short license value carries a restrictive marker.

    Checked before name mapping and body detection so an explicit restriction
    is never overridden: ``Commercial Apache License version 2.0`` must not be
    resolved to ``Apache-2.0`` because the body signature matches, and
    ``Limited Use License`` must not reach the open-source hints.

    Args:
        value: Collapsed license value.

    Returns:
        True when the value is short enough to be a license name and contains
        a proprietary marker.
    """
    if not value or len(value) > _MAX_MARKER_LEN:
        return False
    lowered = value.lower()
    return any(marker in lowered for marker in _PROPRIETARY_MARKERS)
