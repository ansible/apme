# TASK-006: Remove Native UI After Replacement Acceptance

## Parent Requirement

[REQ-021](../requirement.md), AC4.

## Status

Complete

## Description

Removed the native SPA and its build/deployment artifacts. No migration or
support window is provided.

## Prerequisites

TASK-004 feature coverage and TASK-005 actual-host acceptance.

> **Operator direction (PR #1063):** remove the old UI immediately with no
> compatibility path; live two-host acceptance remains tracked separately in
> #833.

## Implementation Notes

Retired the legacy nginx SPA assets, native frontend workspace/pages/vendor snapshot,
native-only tox/CI jobs and tests, and stale deployment/architecture references.
Retained shared packages, Gateway data/identity/API, engine topology, CLI, and
the RHDH/Backstage Local image at `containers/ui/`.

## Files to Create/Modify

Native frontend source/vendor snapshot, nginx image, Podman/bootc definitions,
CI/docs, and external Operator deployment references as needed.

## Verification

Build/deployment checks confirm backend and CLI operation after image removal.
Live two-host acceptance and measurements remain tracked in #833.

## Acceptance Criteria Reference

AC4 replacement and removal without a required migration path.
