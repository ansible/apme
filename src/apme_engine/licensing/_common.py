"""Shared types and constants."""

from __future__ import annotations

import re
from typing import Final, Literal

LicenseStatus = Literal["open-source", "proprietary", "unknown"]

OPEN_SOURCE: Final[LicenseStatus] = "open-source"

PROPRIETARY: Final[LicenseStatus] = "proprietary"

UNKNOWN: Final[LicenseStatus] = "unknown"

CUSTOM_LICENSE_PREFIX: Final = "LicenseRef-"

_DEPRECATED_PLUS_RE: Final[re.Pattern[str]] = re.compile(r"(?<![\w.+-])([A-Za-z][A-Za-z0-9.\-]*)\+")

_MAX_NAME_LEN: Final = 60

_MAX_COMPOUND_NAME_LEN: Final = 120

_MAX_EXPRESSION_LEN: Final = 200

_MAX_STATUS_EXPRESSION_LEN: Final = 4096

_MAX_CANONICAL_EXPRESSION_LEN: Final = _MAX_STATUS_EXPRESSION_LEN * 3

_MAX_MARKER_LEN: Final = 80

_TITLE_WINDOW: Final = 1000

_MAX_LICENSE_FILES: Final = 32

_MAX_LICENSE_FILE_BYTES: Final = 64 * 1024

_OSI_APPROVED: Final[frozenset[str]] = frozenset(
    {
        "0BSD",
        "AFL-3.0",
        "AGPL-3.0-only",
        "AGPL-3.0-or-later",
        "Apache-1.1",
        "Apache-2.0",
        "APL-1.0",
        "Artistic-1.0",
        "Artistic-1.0-Perl",
        "Artistic-2.0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "BSD-3-Clause-Clear",
        "BSD-4-Clause",
        "BSL-1.0",
        "CDDL-1.0",
        "CDDL-1.1",
        "CPL-1.0",
        "ECL-2.0",
        "EPL-1.0",
        "EPL-2.0",
        "EUPL-1.1",
        "EUPL-1.2",
        "GPL-1.0-only",
        "GPL-1.0-or-later",
        "GPL-2.0-only",
        "GPL-2.0-or-later",
        "GPL-3.0-only",
        "GPL-3.0-or-later",
        "IPL-1.0",
        "ISC",
        "LGPL-2.0-only",
        "LGPL-2.0-or-later",
        "LGPL-2.1-only",
        "LGPL-2.1-or-later",
        "LGPL-3.0-only",
        "LGPL-3.0-or-later",
        "MIT",
        "MIT-0",
        "MPL-1.0",
        "MPL-1.1",
        "MPL-2.0",
        "MPL-2.0-no-copyleft-exception",
        "MS-PL",
        "MS-RL",
        "MulanPSL-2.0",
        "NCSA",
        "NTP",
        "OFL-1.1",
        "OpenSSL",
        "PHP-3.01",
        "PostgreSQL",
        "PSF-2.0",
        "Python-2.0",
        "QPL-1.0",
        "Ruby",
        "Sleepycat",
        "UCL-1.0",
        "Unlicense",
        "UPL-1.0",
        "Vim",
        "W3C",
        "X11",
        "Zlib",
        "ZPL-2.0",
        "ZPL-2.1",
    }
)

_PUBLIC_DOMAIN_LIKE: Final[frozenset[str]] = frozenset({"CC0-1.0", "WTFPL"})

_NON_OPEN_SOURCE_IDS: Final[frozenset[str]] = frozenset(
    {
        "BUSL-1.1",
        "Commons-Clause",
        "Elastic-2.0",
        "JSON",
        "PolyForm-Free-Trial-1.0.0",
        "PolyForm-Internal-Use-1.0.0",
        "PolyForm-Noncommercial-1.0.0",
        "PolyForm-Shield-1.0.0",
        "PolyForm-Small-Business-1.0.0",
        "SSPL-1.0",
    }
)

_PROPRIETARY_MARKERS: Final[tuple[str, ...]] = (
    "proprietary",
    "commercial",
    "commons clause",
    "commons-clause",
    "all rights reserved",
    "closed source",
    "confidential",
    "end user license agreement",
    "eula",
    "internal use only",
    "not for redistribution",
    "non-commercial",
    "noncommercial",
)

_SUPPLEMENTAL_RESTRICTIONS: Final[tuple[tuple[str, str], ...]] = (
    ("commons clause", "Commons Clause"),
    ("commons-clause", "Commons Clause"),
)

_TEXT_TO_SPDX: Final[dict[str, str]] = {
    "apache 2.0": "Apache-2.0",
    "apache license": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "apache software license 2.0": "Apache-2.0",
    "bsd 2-clause": "BSD-2-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "bsd-2-clause": "BSD-2-Clause",
    "bsd-3-clause": "BSD-3-Clause",
    "gnu affero general public license v3": "AGPL-3.0-only",
    "gnu affero general public license v3 or later (agplv3+)": "AGPL-3.0-or-later",
    "gnu general public license v2 (gplv2)": "GPL-2.0-only",
    "gnu general public license v2 or later (gplv2+)": "GPL-2.0-or-later",
    "gnu general public license v3 (gplv3)": "GPL-3.0-only",
    "gnu general public license v3 or later (gplv3+)": "GPL-3.0-or-later",
    "gnu lesser general public license v2 (lgplv2)": "LGPL-2.0-only",
    "gnu lesser general public license v2 or later (lgplv2+)": "LGPL-2.0-or-later",
    "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0-only",
    "gnu lesser general public license v3 or later (lgplv3+)": "LGPL-3.0-or-later",
    "isc license": "ISC",
    "isc license (iscl)": "ISC",
    "isc licence": "ISC",
    "lgpl-2.0+": "LGPL-2.0-or-later",
    "lgpl-3.0+": "LGPL-3.0-or-later",
    "mit license": "MIT",
    "mit licence": "MIT",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "mpl 2.0": "MPL-2.0",
    "psf": "PSF-2.0",
    "psfl": "PSF-2.0",
    "python software foundation license": "PSF-2.0",
    "the mit license (mit)": "MIT",
    "the unlicense (unlicense)": "Unlicense",
    "unlicense": "Unlicense",
}

_TROVE_TO_SPDX: Final[dict[str, str]] = {
    "License :: OSI Approved :: Apache Software License": "Apache-2.0",
    "License :: OSI Approved :: Boost Software License 1.0 (BSL-1.0)": "BSL-1.0",
    "License :: OSI Approved :: Eclipse Public License 2.0 (EPL-2.0)": "EPL-2.0",
    "License :: OSI Approved :: GNU Affero General Public License v3": "AGPL-3.0-only",
    "License :: OSI Approved :: GNU Affero General Public License v3 or later (AGPLv3+)": "AGPL-3.0-or-later",
    "License :: OSI Approved :: GNU General Public License v2 (GPLv2)": "GPL-2.0-only",
    "License :: OSI Approved :: GNU General Public License v2 or later (GPLv2+)": "GPL-2.0-or-later",
    "License :: OSI Approved :: GNU General Public License v3 (GPLv3)": "GPL-3.0-only",
    "License :: OSI Approved :: GNU General Public License v3 or later (GPLv3+)": "GPL-3.0-or-later",
    "License :: OSI Approved :: GNU Lesser General Public License v2 (LGPLv2)": "LGPL-2.0-only",
    "License :: OSI Approved :: GNU Lesser General Public License v2 or later (LGPLv2+)": "LGPL-2.0-or-later",
    "License :: OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0-only",
    "License :: OSI Approved :: GNU Lesser General Public License v3 or later (LGPLv3+)": "LGPL-3.0-or-later",
    "License :: OSI Approved :: ISC License (ISCL)": "ISC",
    "License :: OSI Approved :: MIT License": "MIT",
    "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "License :: OSI Approved :: Python Software Foundation License": "PSF-2.0",
    "License :: OSI Approved :: The Unlicense (Unlicense)": "Unlicense",
    "License :: OSI Approved :: zlib/libpng License": "Zlib",
}

_OSI_CLASSIFIER_PREFIX: Final = "license :: osi approved ::"

_OPEN_SOURCE_HINTS: Final[tuple[str, ...]] = (
    "apache",
    "artistic",
    "bsd",
    "cc0",
    "eclipse public license",
    "eupl",
    "gpl",
    "isc",
    "lgpl",
    "mit",
    "mozilla public license",
    "mpl",
    "public domain",
    "python software foundation",
    "unlicense",
    "zlib",
)

_OPEN_SOURCE_IDS: Final[frozenset[str]] = _OSI_APPROVED | _PUBLIC_DOMAIN_LIKE

_OPEN_SOURCE_HINT_RE: Final[re.Pattern[str]] = re.compile(
    "|".join(rf"(?<![a-z]){re.escape(hint)}(?:[- ]?v?\d+(?:\.\d+)?\+?)?(?![a-z])" for hint in _OPEN_SOURCE_HINTS)
)

_COMPOUND_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[()]|\b(?:and|or|with)\b", re.IGNORECASE)

_LIST_JOIN_RE: Final[re.Pattern[str]] = re.compile(r" (?:AND|OR|WITH) ")

_LICENSE_FILE_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[^\s/\\]+\.[A-Za-z]{2,5}$")

_UNVERIFIED_LICENSES: Final = "LICENSES/ directory could not be verified"

_EXPRESSION_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"\(|\)|[^\s()]+")

_EXPRESSION_OPERATORS: Final[frozenset[str]] = frozenset({"AND", "OR", "WITH"})
