"""GraphRule R501: Suggest collection dependencies for unresolved modules."""

from dataclasses import dataclass

from apme_engine.graph.content_graph import ContentGraph, NodeType
from apme_engine.graph.rule_base import GraphRule, GraphRuleResult
from apme_engine.graph.rules._module_collection_map import module_collection_map
from apme_engine.graph.types import RuleTag as Tag
from apme_engine.graph.types import Severity, YAMLDict, YAMLValue

_TASK_TYPES = frozenset({NodeType.TASK, NodeType.HANDLER})

# Task include/import action names: these are dynamic control-flow actions,
# never collection modules.  Kept in sync with L037.
_INCLUDE_IMPORT_ACTIONS = frozenset(
    {
        "include",
        "include_tasks",
        "import_tasks",
        "include_role",
        "import_role",
        "include_vars",
        "ansible.builtin.include",
        "ansible.builtin.include_tasks",
        "ansible.builtin.import_tasks",
        "ansible.builtin.include_role",
        "ansible.builtin.import_role",
        "ansible.builtin.include_vars",
        "ansible.legacy.include",
        "ansible.legacy.include_tasks",
        "ansible.legacy.import_tasks",
        "ansible.legacy.include_role",
        "ansible.legacy.import_role",
        "ansible.legacy.include_vars",
    }
)


def _looks_resolved(module: str) -> bool:
    """Return whether ``module`` looks like an Ansible FQCN.

    Args:
        module: Declared module string from the task node.

    Returns:
        True when ``module`` has at least three dot-separated segments.
    """
    return len(module.split(".")) >= 3


@dataclass
class DependencySuggestionGraphRule(GraphRule):
    """Suggest collections that provide unresolved module names.

    Fires once on the PLAYBOOK node, walking task/handler descendants.  A
    task is a candidate when it declares a short module name that (a) is
    present in the static ``module_collection_map.json`` (generated at image
    build time from a curated collection set; ``ansible.builtin`` names are
    excluded from the map so builtin modules are never suggested) and (b)
    is not already covered by the play's ``collections:`` search context.

    The rule is advisory (severity INFO) and performs only in-process hash
    lookups; no network access happens at scan time (invariant 11).

    Attributes:
        rule_id: Rule identifier.
        description: Rule description.
        enabled: Whether the rule is enabled.
        name: Rule name.
        version: Rule version.
        severity: Severity level.
        tags: Rule tags.
    """

    rule_id: str = "R501"
    description: str = "Suggest collection dependency for unresolved modules"
    enabled: bool = True
    name: str = "DependencySuggestionRule"
    version: str = "v0.0.1"
    severity: Severity = Severity.INFO
    tags: tuple[str, ...] = (Tag.DEPENDENCY,)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Match only PLAYBOOK nodes so the rule fires once per playbook.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to check.

        Returns:
            True for playbook-level nodes.
        """
        node = graph.get_node(node_id)
        if node is None:
            return False
        return node.node_type == NodeType.PLAYBOOK

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Collect module -> collection suggestions across the playbook.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the playbook node.

        Returns:
            GraphRuleResult with ``verdict`` True and suggestion details, or
            ``verdict`` False when no mappable unresolved modules remain, or
            None if the playbook node is missing.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None

        mapping = module_collection_map()
        suggestions: list[YAMLValue] = []
        per_collection: dict[str, set[str]] = {}
        for desc_id in sorted(
            graph.descendants(node_id),
            key=lambda d: (n.file_path, n.line_start, d) if (n := graph.get_node(d)) else ("", 0, d),
        ):
            desc = graph.get_node(desc_id)
            if desc is None or desc.node_type not in _TASK_TYPES:
                continue
            module = (desc.module or "").strip()
            if not module or _looks_resolved(module) or module in _INCLUDE_IMPORT_ACTIONS:
                continue
            collection = mapping.get(module)
            if collection is None:
                continue
            # Task-level ansible search context: a collection named on the
            # play already resolves the short name, so don't suggest it.
            if collection in (desc.collections_in_play or []):
                continue
            entry: YAMLDict = {
                "module": module,
                "collection": collection,
                "file": desc.file_path,
                "line": desc.line_start,
            }
            suggestions.append(entry)
            per_collection.setdefault(collection, set()).add(module)

        if not suggestions:
            return GraphRuleResult(
                verdict=False,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )

        by_collection = ", ".join(
            f"{collection} ({', '.join(sorted(modules))})" for collection, modules in sorted(per_collection.items())
        )
        message = f"Unresolved modules may require: {by_collection}. Consider adding them to requirements.yml."
        collections: YAMLDict = {}
        for collection_name, modules in sorted(per_collection.items()):
            collections[collection_name] = [module for module in sorted(modules)]
        detail: YAMLDict = {
            "message": message,
            "suggestions": suggestions,
            "collections": collections,
        }
        return GraphRuleResult(
            verdict=True,
            detail=detail,
            node_id=node_id,
            file=(node.file_path, node.line_start),
        )
