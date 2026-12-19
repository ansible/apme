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

## Implementation Notes

Removed the legacy UI image directory, native frontend workspace/pages/vendor snapshot,
native-only tox/CI jobs and tests, and stale deployment/architecture references.
Retained shared packages, Gateway data/identity/API, engine topology, CLI, and
the RHDH/Backstage Local image.

## Files to Create/Modify

Native frontend source/vendor snapshot, nginx image, Podman/bootc definitions,
CI/docs, and external Operator deployment references as needed.

## Verification

New-host acceptance passes and no required feature depends on native code. Build
and deployment checks confirm backend and CLI operation after image removal.

## Acceptance Criteria Reference

AC4 replacement and removal without a required migration path.
