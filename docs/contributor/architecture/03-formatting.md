# 03 — Formatting

> Previous: [02 — Session Management](02-session-management.md) | Next: [04 — Parse and Graph Construction](04-parse-and-graph.md)

## Purpose

Before scanning, the Engine normalizes all YAML files to a consistent format.
This ensures that formatting differences do not produce false-positive
violations. A second format pass verifies idempotency.

Check and remediate run formatting inside the `FixSession` pipeline. Standalone
`apme format` uses the `Format`/`FormatStream` utility RPCs (approved exceptions
per ADR-039).

## Sequence

```mermaid
sequenceDiagram
    participant Engine as EngineServicer
    participant Formatter as format_content()
    participant FS as Temp Directory

    Engine->>Engine: progress("Formatting N file(s)...")
    Engine->>Formatter: _format_files(all_files)
    Formatter-->>Engine: FileDiff[] (changed files)

    alt Files changed
        Engine->>FS: Write formatted content
        Engine->>Engine: Update working_files
        Engine-->>CLI: progress("Formatted N file(s)")
    end

    Engine->>Formatter: _format_files(formatted_files)
    Formatter-->>Engine: FileDiff[] (idempotency check)

    alt Not idempotent
        Engine-->>CLI: progress(WARNING: not idempotent)
    end
```

## Format Phase

Inside `_session_process()`, the format phase runs as Phase 1:

1. **Format pass** — `_format_files()` is called in an executor
   (`run_in_executor`) on all uploaded files. Only `.yml` and `.yaml` files
   are processed. Each file is run through `format_content()` from
   `src/apme_engine/formatter.py`.

2. **Apply changes** — For files whose content changed, the formatted bytes
   are written to the temp directory and stored in `session.working_files`.
   A `FileDiff` proto is created with original and formatted content plus a
   unified diff.

3. **Idempotency check** — The formatter runs again on the already-formatted
   files. If any diffs are produced, `session.idempotency_ok` is set to
   `False` and a warning is emitted. This catches formatter bugs or
   pathological inputs.

## What the Formatter Does

`format_content()` normalizes YAML formatting:

- Consistent indentation (2 spaces)
- Key ordering within tasks and plays
- Block-style task/play containers so graph nodes have separate source lines
- Jinja2 spacing normalization
- Trailing whitespace and newline cleanup
- Quote style consistency

The formatter uses `ruamel.yaml` for comment-preserving round-trips.

Formatting preserves the casing of every `name` value, including play and task
labels. Capitalization is handled by the L025 rule and deterministic remediation
for identified plays, tasks, handlers, and task blocks. Thus `apme format` preserves
name casing, while `apme remediate` corrects it when L025 is enabled. Metadata and
variable values keep their original casing regardless of filename.

Block-style container expansion is limited to identified play/task sources;
other data lists retain their flow style. Collection-qualified
`import_playbook` directives are plays and do not receive task-list spacing.
Check output can now include enabled L025 findings that the formatter previously
silently corrected. CI jobs that relied on `apme format` for L025 compliance
must run `apme remediate` explicitly.

Source discovery and formatting share bounded task-source context, including
conventional role `includes/` and test sources. Data/fixture directories remain
excluded from task transforms. Inline sibling tasks are expanded before graph
construction so each independently remediated node has its own source lines.
Directory formatting carries its selected root into classification. Upload
batches infer standalone roles from the same canonical `tasks/main.*` and
`meta/main.*` entry points used by loading, without probing client filesystem
paths. Enclosing role directories outside the selected root grant no context.
The first data/source boundary owns its subtree: a deeper directory named
`tasks` or `includes` cannot turn a test fixture or role variable file into a
task source. Selecting a task directory retains that directory's own context.
Complete requirements-shaped lists, including unnamed includes and plain role
entries, remain data in role test sources even when those roots permit custom
modules. Classification uses entry structure;
executable task files named `requirements.yml` remain eligible.

## Format Diffs in the Pipeline

Format diffs are captured on the session and included in the final
`Tier1Summary` event sent to the client. This lets `check` mode show what
formatting changes would be applied, and `remediate` mode includes them
in the written patches.

The diffs are also stored in `session.format_diffs` for session resume
replay.

## Standalone Format Command

`apme format` uses a separate code path — the `Format` (unary) and
`FormatStream` (streaming) RPCs, defined in `engine.proto`. These bypass the
full `FixSession` pipeline and return `FormatResponse` with diffs directly.

The CLI's `format_cmd.py` handles:
- `--apply` — writes formatted files in place
- `--check` — exits with code 1 if any files would change (CI mode)
- `--exclude` — glob patterns to skip

## Key Source Files

| File | Key functions |
|------|---------------|
| `src/apme_engine/daemon/engine_server_core.py` | `_format_files()` |
| `src/apme_engine/daemon/engine_session_protocol.py` | `_session_process()` (Phase 1-2) |
| `src/apme_engine/formatter.py` | `format_content()` |
| `src/apme_engine/cli/format_cmd.py` | `run_format()` |

---

> Next: [04 — Parse and Graph Construction](04-parse-and-graph.md)
