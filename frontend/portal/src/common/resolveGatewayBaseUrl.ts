/*
 * Copyright Red Hat
 *
 * Effective APME Gateway URL: portal-settings override, then app-config.
 */

import { NotAllowedError } from "@backstage/errors";
import type { ApmePortalSettingsData } from "./resolveScanTarget";
import { trimTrailingSlashes } from "./trimTrailingSlashes";

export type GatewayBaseUrlSource = "global" | "config";

export class InvalidGatewayBaseUrlError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "InvalidGatewayBaseUrlError";
  }
}

/**
 * Normalize an http(s) Gateway URL: trim, drop trailing slash, reject
 * credentials / query / fragment. Empty input is unset (undefined).
 */
export function normalizeGatewayBaseUrl(
  raw?: string | null,
): string | undefined {
  if (raw === undefined || raw === null) {
    return undefined;
  }
  const trimmed = raw.trim();
  if (!trimmed) {
    return undefined;
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new InvalidGatewayBaseUrlError(
      "APME service URL must be a valid http(s) URL",
    );
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new InvalidGatewayBaseUrlError(
      "APME service URL must use http or https",
    );
  }
  if (parsed.username || parsed.password) {
    throw new InvalidGatewayBaseUrlError(
      "APME service URL must not include credentials",
    );
  }
  if (parsed.search || parsed.hash) {
    throw new InvalidGatewayBaseUrlError(
      "APME service URL must not include a query string or fragment",
    );
  }

  const path = trimTrailingSlashes(parsed.pathname);
  return `${parsed.origin}${path === "/" ? "" : path}`;
}

/** Only the Gateway configured by the deployment may receive SCM tokens. */
export function scmCredentialGateway(
  effectiveBaseUrl: string,
  configBaseUrl: string,
): string | undefined {
  const configured = normalizeGatewayBaseUrl(configBaseUrl);
  return configured && normalizeGatewayBaseUrl(effectiveBaseUrl) === configured
    ? configured
    : undefined;
}

export function requireScmCredentialGateway(
  effectiveBaseUrl: string,
  configBaseUrl: string,
): string {
  const configured = scmCredentialGateway(effectiveBaseUrl, configBaseUrl);
  if (configured) {
    return configured;
  }
  throw new NotAllowedError(
    "SCM credentials require the Gateway URL configured by the deployment",
  );
}

export interface ResolveGatewayBaseUrlInput {
  store?: ApmePortalSettingsData;
  configBaseUrl: string;
}

export interface GatewayBaseUrlResolution {
  effective: string;
  source: GatewayBaseUrlSource;
}

/** Resolve the Gateway URL the backend should call (store > app-config). */
export function resolveGatewayBaseUrl(
  input: ResolveGatewayBaseUrlInput,
): GatewayBaseUrlResolution {
  let fromStore: string | undefined;
  try {
    fromStore = normalizeGatewayBaseUrl(input.store?.global?.gatewayBaseUrl);
  } catch {
    fromStore = undefined;
  }
  if (fromStore) {
    return { effective: fromStore, source: "global" };
  }

  let fromConfig: string | undefined;
  try {
    fromConfig = normalizeGatewayBaseUrl(input.configBaseUrl);
  } catch {
    fromConfig = undefined;
  }
  return {
    effective: fromConfig ?? trimTrailingSlashes(input.configBaseUrl),
    source: "config",
  };
}
