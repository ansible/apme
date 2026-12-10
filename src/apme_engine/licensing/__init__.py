"""Package split from the original oversized module."""

from __future__ import annotations

from ._collection import (
    _collection_root as _collection_root,
)
from ._collection import (
    _contained_dir as _contained_dir,
)
from ._collection import (
    _contained_path as _contained_path,
)
from ._collection import (
    _license_body_value as _license_body_value,
)
from ._collection import (
    _licenses_directory_ids as _licenses_directory_ids,
)
from ._collection import (
    _read_license_body as _read_license_body,
)
from ._collection import (
    _supplemental_restriction as _supplemental_restriction,
)
from ._collection import (
    join_licenses as join_licenses,
)
from ._collection import (
    license_from_collection_files as license_from_collection_files,
)
from ._common import (
    _COMPOUND_TOKEN_RE as _COMPOUND_TOKEN_RE,
)
from ._common import (
    _DEPRECATED_PLUS_RE as _DEPRECATED_PLUS_RE,
)
from ._common import (
    _EXPRESSION_OPERATORS as _EXPRESSION_OPERATORS,
)
from ._common import (
    _EXPRESSION_TOKEN_RE as _EXPRESSION_TOKEN_RE,
)
from ._common import (
    _LICENSE_FILE_NAME_RE as _LICENSE_FILE_NAME_RE,
)
from ._common import (
    _LIST_JOIN_RE as _LIST_JOIN_RE,
)
from ._common import (
    _MAX_CANONICAL_EXPRESSION_LEN as _MAX_CANONICAL_EXPRESSION_LEN,
)
from ._common import (
    _MAX_COMPOUND_NAME_LEN as _MAX_COMPOUND_NAME_LEN,
)
from ._common import (
    _MAX_EXPRESSION_LEN as _MAX_EXPRESSION_LEN,
)
from ._common import (
    _MAX_LICENSE_FILE_BYTES as _MAX_LICENSE_FILE_BYTES,
)
from ._common import (
    _MAX_LICENSE_FILES as _MAX_LICENSE_FILES,
)
from ._common import (
    _MAX_MARKER_LEN as _MAX_MARKER_LEN,
)
from ._common import (
    _MAX_NAME_LEN as _MAX_NAME_LEN,
)
from ._common import (
    _MAX_STATUS_EXPRESSION_LEN as _MAX_STATUS_EXPRESSION_LEN,
)
from ._common import (
    _NON_OPEN_SOURCE_IDS as _NON_OPEN_SOURCE_IDS,
)
from ._common import (
    _OPEN_SOURCE_HINT_RE as _OPEN_SOURCE_HINT_RE,
)
from ._common import (
    _OPEN_SOURCE_HINTS as _OPEN_SOURCE_HINTS,
)
from ._common import (
    _OPEN_SOURCE_IDS as _OPEN_SOURCE_IDS,
)
from ._common import (
    _OSI_APPROVED as _OSI_APPROVED,
)
from ._common import (
    _OSI_CLASSIFIER_PREFIX as _OSI_CLASSIFIER_PREFIX,
)
from ._common import (
    _PROPRIETARY_MARKERS as _PROPRIETARY_MARKERS,
)
from ._common import (
    _PUBLIC_DOMAIN_LIKE as _PUBLIC_DOMAIN_LIKE,
)
from ._common import (
    _SUPPLEMENTAL_RESTRICTIONS as _SUPPLEMENTAL_RESTRICTIONS,
)
from ._common import (
    _TEXT_TO_SPDX as _TEXT_TO_SPDX,
)
from ._common import (
    _TITLE_WINDOW as _TITLE_WINDOW,
)
from ._common import (
    _TROVE_TO_SPDX as _TROVE_TO_SPDX,
)
from ._common import (
    _UNVERIFIED_LICENSES as _UNVERIFIED_LICENSES,
)
from ._common import (
    CUSTOM_LICENSE_PREFIX as CUSTOM_LICENSE_PREFIX,
)
from ._common import (
    OPEN_SOURCE as OPEN_SOURCE,
)
from ._common import (
    PROPRIETARY as PROPRIETARY,
)
from ._common import (
    UNKNOWN as UNKNOWN,
)
from ._common import (
    LicenseStatus as LicenseStatus,
)
from ._resolve import (
    resolve_license as resolve_license,
)
from ._spdx import (
    _canonical_declared_expression as _canonical_declared_expression,
)
from ._spdx import (
    _canonicalize as _canonicalize,
)
from ._spdx import (
    _collapse as _collapse,
)
from ._spdx import (
    _normalize_or_later as _normalize_or_later,
)
from ._spdx import (
    canonical_spdx as canonical_spdx,
)
from ._spdx import (
    is_spdx_id as is_spdx_id,
)
from ._spdx import (
    text_to_spdx as text_to_spdx,
)
from ._status import (
    _classify_compound as _classify_compound,
)
from ._status import (
    _classify_expression as _classify_expression,
)
from ._status import (
    _combine_and as _combine_and,
)
from ._status import (
    _combine_or as _combine_or,
)
from ._status import (
    _evaluate_and as _evaluate_and,
)
from ._status import (
    _evaluate_operand as _evaluate_operand,
)
from ._status import (
    _evaluate_or as _evaluate_or,
)
from ._status import (
    _identifier_status as _identifier_status,
)
from ._status import (
    _is_compound_name as _is_compound_name,
)
from ._status import (
    _is_non_open_source_id as _is_non_open_source_id,
)
from ._status import (
    _operand_status as _operand_status,
)
from ._status import (
    classify_license as classify_license,
)
from ._text import (
    _has_proprietary_marker as _has_proprietary_marker,
)
from ._text import (
    _looks_like_license_body as _looks_like_license_body,
)
from ._text import (
    detect_license_text as detect_license_text,
)
from ._text import (
    license_from_classifiers as license_from_classifiers,
)
