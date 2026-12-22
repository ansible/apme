"""Auto-register all transforms into a default registry."""

from __future__ import annotations

from apme_engine.remediation.registry import TransformRegistry
from apme_engine.remediation.transforms.L007_shell_to_command import fix_shell_to_command
from apme_engine.remediation.transforms.L008_local_action import fix_local_action
from apme_engine.remediation.transforms.L009_empty_string import fix_empty_string
from apme_engine.remediation.transforms.L010_ignore_errors import fix_ignore_errors
from apme_engine.remediation.transforms.L011_literal_bool import fix_literal_bool
from apme_engine.remediation.transforms.L012_latest import fix_latest
from apme_engine.remediation.transforms.L013_changed_when import fix_changed_when
from apme_engine.remediation.transforms.L015_jinja_when import fix_jinja_when
from apme_engine.remediation.transforms.L018_become import fix_become
from apme_engine.remediation.transforms.L020_octal_mode import fix_octal_mode
from apme_engine.remediation.transforms.L021_missing_mode import fix_missing_mode
from apme_engine.remediation.transforms.L022_pipefail import fix_pipefail
from apme_engine.remediation.transforms.L025_name_casing import fix_name_casing
from apme_engine.remediation.transforms.L043_bare_vars import fix_bare_vars
from apme_engine.remediation.transforms.L046_no_free_form import fix_free_form
from apme_engine.remediation.transforms.L047_no_log import fix_no_log
from apme_engine.remediation.transforms.L084_subtask_prefix import fix_subtask_prefix
from apme_engine.remediation.transforms.M001_fqcn import fix_fqcn
from apme_engine.remediation.transforms.M006_become_unreachable import fix_become_unreachable
from apme_engine.remediation.transforms.M008_bare_include import fix_bare_include
from apme_engine.remediation.transforms.M009_with_to_loop import fix_with_to_loop


def build_default_registry() -> TransformRegistry:
    """Create a registry with all built-in transforms.

    Returns:
        TransformRegistry populated with L/M rule transforms.
    """
    reg = TransformRegistry()

    # Node transforms (CommentedMap task, used via ContentGraph.apply_transform)
    reg.register_node("L007", fix_shell_to_command)
    reg.register_node("L008", fix_local_action)
    reg.register_node("L009", fix_empty_string)
    reg.register_node("L010", fix_ignore_errors)
    reg.register_node("L011", fix_literal_bool)
    reg.register_node("L012", fix_latest)
    reg.register_node("L013", fix_changed_when)
    reg.register_node("L015", fix_jinja_when)
    reg.register_node("L018", fix_become)
    reg.register_node("L021", fix_missing_mode)
    reg.register_node("L022", fix_pipefail)
    reg.register_context("L025", fix_name_casing)
    reg.register_node("L043", fix_bare_vars)
    reg.register_node("L046", fix_free_form)
    reg.register_node("L047", fix_no_log)

    reg.register_node("L020", fix_octal_mode)

    reg.register_node("L084", fix_subtask_prefix)

    # Ansible validator findings carry the canonical rewrite target.
    reg.register_node("M001", fix_fqcn)
    reg.register_node("M002", fix_fqcn)
    reg.register_node("M003", fix_fqcn)
    reg.register_node("M004", fix_fqcn)

    # Keep L002 for backward compatibility with older scan results.
    reg.register_node("L002", fix_fqcn)

    # L005 includes the resolved FQCN from the engine hierarchy.
    reg.register_node("L005", fix_fqcn)
    # L026 is deterministic when its finding has a canonical resolved target.
    # Unresolved short names are held for manual review rather than sent to AI.
    reg.register_node("L026", fix_fqcn)

    # Migration rules
    reg.register_node("M006", fix_become_unreachable)
    reg.register_node("M008", fix_bare_include)
    reg.register_node("M009", fix_with_to_loop)

    return reg
