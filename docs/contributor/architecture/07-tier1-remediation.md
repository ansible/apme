# 07 — Tier 1 Deterministic Remediation

> Previous: [06 — Validator Fan-out](06-validator-fanout.md) | Next: [08 — AI-Assisted Remediation](08-ai-remediation.md)

## Purpose

Tier 1 remediation applies deterministic transforms to fix violations that
have known, mechanical solutions. The convergence loop applies transforms,
rescans dirty nodes, and repeats until no more Tier 1 violations can be
fixed or the pass limit is reached.

## Sequence

```mermaid
flowchart TD
    A[Initial violations from scan] --> B[partition_violations]
    B --> C{Tier 1 non-empty?}
    C -->|Yes| D[Apply transforms to graph nodes]
    D --> E[Mark nodes dirty]
    E --> F[Rescan dirty nodes]
    F --> G{New Tier 1 fixable?}
    G -->|Yes, count decreasing| C
    G -->|No| H{Tier 2 candidates?}
    G -->|Count not decreasing| I[Oscillation — break]
    C -->|No| H
    H -->|Yes, AI enabled| J["Stage 08: AI Remediation"]
    H -->|No| K[Convergence complete]
    I --> K
```

## Violation Partitioning

`src/apme_engine/remediation/partition.py` — `partition_violations()` routes
each violation to one of three tiers:

| Tier | Criteria | Example |
|------|----------|---------|
| **Tier 1** | Registry has a deterministic transform | L007, L013, M001 |
| **Tier 2** | Scope is `task` or `block`, not cross-file, `ai_proposable=True` | L011 (complex naming) |
| **Tier 3** | Play/role/collection scope, cross-file / data-flow rules, or `info` severity | R111, R112, L006, L080, play-level |

The routing uses scope metadata (ADR-026) for normal routing. The explicit
`CROSS_FILE_RULES` exceptions (R111, R112, L006, L080) are always Tier 3
because a node-local fix would change the producer without rewriting
readers (role inventory, register consumers, or `set_fact` references).

## TransformRegistry

`src/apme_engine/remediation/registry.py` — `TransformRegistry` maps rule IDs
to node-level transform functions:

```python
NodeTransformFn = Callable[[CommentedMap, ViolationDict], bool]
ContextNodeTransformFn = Callable[[CommentedMap, ViolationDict, TransformEditContext], bool]
NodeTransformCallable = NodeTransformFn | ContextNodeTransformFn
```

Each transform receives a `ruamel.yaml` `CommentedMap` (the parsed task/block)
and the violation dict. It modifies the map in-place and returns `True` if a
change was made. Transforms preserve YAML comments because they operate on
`ruamel.yaml` objects, not raw strings. Transforms that need sibling context
(such as L025 updating `notify` references) may optionally accept a third
`TransformEditContext` parameter; staged sibling edits commit only when the
transform succeeds, each transform's coupled edits are approved/rejected as
one unit, and independent transforms sharing a side-effect node stay
separately reviewable. Owner proposals include each coupled node's diff and
file path for review.

`src/apme_engine/remediation/transforms/__init__.py` —
`build_default_registry()` registers the built-in transforms defined under
`src/apme_engine/remediation/transforms/`.

## ContentGraph.apply_transform()

The `ContentGraph` is the mutable working copy (ADR-044). When a transform
is applied:

1. The node's `yaml_lines` are parsed with `ruamel.yaml` into a
   `CommentedMap`.
2. The transform function modifies the map.
3. The modified map is dumped back to YAML text.
4. `node.update_from_yaml()` stores the new text and updates the content
   hash.
5. For context-aware transforms, staged related-node edits are committed
   through the `TransformEditContext`; their replayable edit snapshots and
   those nodes are added to the dirty set so coupled decisions stay atomic
   without approving unrelated edits on the same nodes.
6. The node is added to the graph's dirty set.

When a task fragment references a YAML anchor defined outside the fragment
(for example a merge key whose anchor lives in play `vars`), the fragment
cannot be parsed standalone. `apply_transform()` parses a sanitized copy to
run the transform, then splices supported top-level scalar edits into the
original text so anchors and merge keys stay intact, and updates the matching
node fields directly.

## Convergence Loop

`GraphRemediationEngine.remediate()` in
`src/apme_engine/remediation/graph_engine.py`:

```
for pass_num in 1..max_passes:
    tier1, tier2, _ = partition_violations(violations, registry)

    if tier1:
        applied = _apply_tier1(graph, registry, tier1)
        if applied == 0: break

        violations = _rescan_and_record(graph, pass_num)
        if new_fixable >= prev_count:
            # Oscillation detected — break
            break
        if new_fixable > 0:
            continue  # Next pass

    # If tier1 exhausted → move to AI (Stage 08)
```

### Oscillation Detection

If the number of Tier 1 fixable violations does not decrease between passes,
the loop breaks with `oscillation_detected=True`. This prevents infinite
loops where Transform A introduces a violation that Transform B fixes, which
re-introduces the original violation.

### Rescan Bridge

During convergence, only dirty nodes are rescanned — not the full project.
The rescan uses multiple strategies depending on the validator:

| Validator | Rescan Method |
|-----------|---------------|
| Native | Full graph with `dirty_node_ids` hint via gRPC |
| OPA | Mini hierarchy payload from `content_node_to_opa_dict()` |
| Ansible | Scoped task nodes from dirty set |
| Gitleaks | Slim graph data from dirty node YAML |

All validator rescans are dispatched via `_build_rescan_bridge()` in
`engine_session_remediation.py`, which uses `asyncio.gather()` for parallel execution
over gRPC.

### Auto-Approval

After the convergence loop completes, deterministic transforms are
auto-approved:

```python
graph.approve_pending(source_filter="deterministic")
```

This promotes all progression entries sourced from deterministic transforms
so that `splice_modifications()` can include them in the final patches.
AI-sourced changes remain pending for human review.

## Example Transform

`src/apme_engine/remediation/transforms/L007_shell_to_command.py`:

```python
def fix_shell_to_command(task: CommentedMap, violation: ViolationDict) -> bool:
    module_key = get_module_key(task)
    # ... check for shell features ...
    rename_key(task, module_key, new_key)
    return True
```

Replaces `shell:` with `command:` when the command string uses no shell
features (pipes, redirects, etc.).

## Node State Tracking

Each `ContentNode` maintains a `progression` list of `NodeState` snapshots:

- `pass_number` — which convergence pass
- `phase` — `"scanned"` or `"transformed"`
- `content_hash` — SHA of the node's YAML at that point
- `violations` — rule IDs active on this node
- `source` — `"deterministic"` or `"ai"`
- `approved` — whether this state is approved for splicing

This history enables the graph to track what changed, when, and why —
supporting both the approval flow and step-by-step diff generation.

## Key Source Files

| File | Key types/functions |
|------|---------------------|
| `src/apme_engine/remediation/graph_engine.py` | `GraphRemediationEngine`, `remediate()`, `_apply_tier1()`, `splice_modifications()` |
| `src/apme_engine/remediation/partition.py` | `partition_violations()`, `classify_violation()` |
| `src/apme_engine/remediation/registry.py` | `TransformRegistry`, `NodeTransformFn` |
| `src/apme_engine/remediation/transforms/` | Built-in transform implementations |
| `src/apme_engine/graph/content_graph.py` | `ContentGraph.apply_transform()`, `ContentNode` |
| `src/apme_engine/daemon/engine_session_remediation.py` | `_session_graph_remediate()`, `_build_rescan_bridge()` |

## Related ADRs

- **ADR-009** — Validators are read-only; remediation is separate
- **ADR-023** — RemediationClass + RemediationResolution
- **ADR-044** — ContentGraph as remediation working copy

---

> Next: [08 — AI-Assisted Remediation](08-ai-remediation.md)
