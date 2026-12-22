"""Shared graph analysis library for APME (ADR-059).

This package contains the ``ContentGraph`` data structure, graph rules,
scanning infrastructure, and shared type definitions used by both the
Engine and the native validator.  The dependency arrow points
from ``engine`` → ``graph``, never the reverse.  This direction is enforced by
``tools/check_graph_boundary.py`` and a pre-commit hook.
"""
