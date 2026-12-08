import type { PluginManifest } from "@ansible/portal-extension-api";
import {
  apmeQualityScanOperation,
  apmeRepositoryDeregisterOperation,
  apmeRepositoryRegisterOperation,
  apmeRepositoryRegisterPermission,
  apmeScanningEntitlement,
  apmeSettingsGetOperation,
  apmeSettingsSaveOperation,
} from "../common/operations";
import { CONTENT_TYPES } from "@ansible/portal-extension-api";
import { ansibleSettingsViewPermission } from "../common/permissions";

/**
 * The host contract version APME was built against.
 * Must match the host's HOST_API_VERSION in validateManifest.ts.
 */
export const APME_API_VERSION = "0.1.0";

/** Capability and operation metadata consumed by the Portal SDK blueprints in ./alpha. */
export const apmeManifest: PluginManifest = {
  id: "apme",
  version: "1.0.0",
  apiVersion: APME_API_VERSION,

  capabilities: [
    // ── Quality assessment ─────────────────────────────────────────────────
    // All quality scanning, violation review, and activity history surfaces.
    {
      id: "apme.quality-assessment",
      ownerPlugin: "apme",
      displayName: "Repository Quality Assessment",
      description:
        "Content quality scanning, violation review, and activity history for playbook repositories. " +
        "Adds fleet-level and per-entity quality tabs, an overview quality card, " +
        "and a violations column to the repository catalog.",
      appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
      entryPoints: [
        {
          id: "apme.quality-assessment.scan-action",
          kind: "entity-action",
          surface: "entity-page",
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          label: "Scan for quality issues",
          order: 10,
          requiredPermission: apmeQualityScanOperation.permission,
          launches: {
            type: "operation",
            operationId: apmeQualityScanOperation.id,
            followOn: { type: "slot", targetSlot: "entity.detail.tabs" },
          },
        },
        // List-level: Fleet Quality tab on the Git Repositories page
        {
          id: "apme.quality-assessment.fleet-quality-tab",
          kind: "page-tab",
          surface: "experience-slot",
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          label: "Quality",
          order: 10,
          launches: {
            type: "slot",
            targetSlot: "catalog.tabs",
          },
        },
        // Entity detail: Quality tab (violations breakdown)
        {
          id: "apme.quality-assessment.quality-tab",
          kind: "entity-tab",
          surface: "entity-page",
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          label: "Quality",
          order: 10,
          launches: {
            type: "slot",
            targetSlot: "entity.detail.tabs",
          },
        },
        // Entity detail: Quality Activity tab (scan history)
        {
          id: "apme.quality-assessment.quality-activity-tab",
          kind: "entity-tab",
          surface: "entity-page",
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          label: "Quality activity",
          order: 15,
          launches: {
            type: "slot",
            targetSlot: "entity.detail.tabs",
          },
        },
        // Entity detail: Overview sidebar quality summary card
        {
          id: "apme.quality-assessment.overview-card",
          kind: "overview-slot",
          surface: "entity-page",
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          label: "Quality summary",
          order: 10,
          launches: {
            type: "slot",
            targetSlot: "entity.overview.secondary",
          },
        },
        // Catalog list: Violations count column
        {
          id: "apme.quality-assessment.violations-column",
          kind: "table-column",
          surface: "catalog-item",
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          label: "Violations",
          order: 10,
          launches: {
            type: "slot",
            targetSlot: "catalog.table.columns",
          },
        },
        {
          id: "apme.quality-assessment.catalog-scan-action",
          kind: "catalog-item-action",
          surface: "catalog-item",
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          label: "Scan for quality issues",
          order: 10,
          requiredPermission: apmeQualityScanOperation.permission,
          launches: {
            type: "operation",
            operationId: apmeQualityScanOperation.id,
          },
        },
      ],
      minimumHostApiVersion: "0.1.0",
    },

    // ── Quality settings ───────────────────────────────────────────────────
    // Quality configuration, rules management. Requires settings permissions.
    {
      id: "apme.quality-settings",
      ownerPlugin: "apme",
      displayName: "Repository Quality Settings",
      description:
        "Quality rule configuration and AI provider settings for APME scanning. " +
        "Visible only to users with ansible.settings.view on the apme capability.",
      appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
      entryPoints: [
        {
          id: "apme.quality-settings.settings-tab",
          kind: "page-tab",
          surface: "experience-slot",
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          label: "Quality settings",
          order: 15,
          launches: {
            type: "slot",
            targetSlot: "catalog.tabs",
          },
          requiredPermission: {
            permission: ansibleSettingsViewPermission,
            resourceRef: "apme",
          },
        },
      ],
      minimumHostApiVersion: "0.1.0",
    },

    // ── Repository lifecycle ───────────────────────────────────────────────
    // Register and deregister playbook repositories for APME scanning.
    {
      id: "apme.repository-lifecycle",
      ownerPlugin: "apme",
      displayName: "Repository Lifecycle",
      description:
        "Register new repositories with the Portal for APME quality scanning, " +
        "and deregister manually-added repositories. " +
        "Registration and deregistration require their respective repository mutation permissions.",
      appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
      entryPoints: [
        // List-level header: "Add repository" scaffolder launcher
        {
          id: "apme.github-repo-url-field",
          kind: "scaffolder-field",
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          surface: "experience-slot",
          label: "GitHub repository URL",
          launches: { type: "slot", targetSlot: "scaffolder.fields" },
        },
        {
          id: "apme.repository-lifecycle.add-repository",
          kind: "entity-action",
          surface: "experience-slot",
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          label: "Add repository",
          order: 10,
          launches: {
            type: "workflow",
            workflowId: "apme.add-repository",
          },
          requiredPermission: apmeRepositoryRegisterPermission,
        },
        {
          id: "apme.repository-lifecycle.deregister-action",
          kind: "entity-action",
          surface: "entity-page",
          label: "Deregister repository",
          order: 20,
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          requiredPermission: apmeRepositoryDeregisterOperation.permission,
          launches: {
            type: "operation",
            operationId: apmeRepositoryDeregisterOperation.id,
          },
        },
        {
          id: "apme.repository-lifecycle.catalog-deregister-action",
          kind: "catalog-item-action",
          surface: "catalog-item",
          label: "Deregister repository",
          order: 20,
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          requiredPermission: apmeRepositoryDeregisterOperation.permission,
          launches: {
            type: "operation",
            operationId: apmeRepositoryDeregisterOperation.id,
          },
        },
      ],
      minimumHostApiVersion: "0.1.0",
    },

    // ── Dependency analysis ────────────────────────────────────────────────
    // Dependency graph and resolution for playbook repositories.
    {
      id: "apme.dependencies",
      ownerPlugin: "apme",
      displayName: "Repository Dependencies",
      description:
        "Dependency analysis for playbook repositories — shows resolved " +
        "collections, roles, and Python requirements detected by APME.",
      appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
      entryPoints: [
        {
          id: "apme.dependencies.dependencies-tab",
          kind: "entity-tab",
          surface: "entity-page",
          appliesToContentTypes: [CONTENT_TYPES.PLAYBOOK_REPOSITORY],
          label: "Dependencies",
          order: 16,
          launches: {
            type: "slot",
            targetSlot: "entity.detail.tabs",
          },
        },
      ],
      minimumHostApiVersion: "0.1.0",
    },
  ],

  entitlements: [apmeScanningEntitlement],

  operations: [
    apmeQualityScanOperation,
    apmeRepositoryRegisterOperation,
    apmeRepositoryDeregisterOperation,
    apmeSettingsGetOperation,
    apmeSettingsSaveOperation,
  ],
};
