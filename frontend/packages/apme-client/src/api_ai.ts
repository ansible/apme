// AI models, engines and provider configuration.
import {
  normalizeApmeAiProviders,
  mergeApmeAiProviderLists,
} from "./aiProviders.js";
import type {
  ApmeAiEnginesResponse,
  ApmeAiProviderConfigureRequest,
} from "./aiProviders.js";
import type { AiModelInfo } from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import {
  ApiError,
  apiFetch,
  discardResponse,
  request,
  configRecord,
} from "./api_core.js";

/** List models available from configured AI providers. */
export function listAiModels(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<AiModelInfo[]> {
  return request(`/ai/models`, undefined, adapter);
}

/** List AI engines supported by the Gateway. */
export function getAiEngines(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<ApmeAiEnginesResponse> {
  return request("/ai/engines", undefined, adapter);
}

/** Fetch provider settings, returning only public metadata because config may contain secrets. */
export async function getAiProviderSettings(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
) {
  const [providers, config] = await Promise.all([
    request<unknown>("/ai/providers", undefined, adapter),
    request<unknown>("/ai/config", undefined, adapter),
  ]);
  return mergeApmeAiProviderLists(
    normalizeApmeAiProviders(providers),
    normalizeApmeAiProviders(config),
  );
}

/** Existing Portal configure + model merge, with visible partial-save failures. */
export async function saveAiProvider(
  id: string,
  configure: ApmeAiProviderConfigureRequest,
  models: string[],
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  if (!/^[A-Za-z0-9_-]+$/.test(id))
    throw new Error(
      "Provider name must contain only letters, numbers, underscores or hyphens",
    );
  const { baseUrl, ...configureFields } = configure;
  const configured = await apiFetch(
    `/ai/provider/${encodeURIComponent(id)}/configure`,
    {
      method: "POST",
      // `null` is this client API's clear sentinel, not an Abbenay configure field.
      body: JSON.stringify(baseUrl === null ? configureFields : configure),
      headers: { "Content-Type": "application/json" },
    },
    adapter,
  );
  try {
    if (!configured.ok)
      throw new ApiError(configured.status, await configured.text());
  } finally {
    await discardResponse(configured);
  }
  try {
    const config = configRecord(
      await request<unknown>("/ai/config", undefined, adapter),
    );
    const current = config.providers;
    if (
      current != null &&
      (typeof current !== "object" || Array.isArray(current))
    )
      throw new Error("Invalid provider configuration");
    const providers = { ...(current as Record<string, unknown> | undefined) };
    const previous = providers[id];
    const prior =
      previous && typeof previous === "object" && !Array.isArray(previous)
        ? previous
        : {};
    const modelOptions = (prior as Record<string, unknown>).models;
    const retainedModels =
      modelOptions &&
      typeof modelOptions === "object" &&
      !Array.isArray(modelOptions)
        ? (modelOptions as Record<string, unknown>)
        : {};
    const updatedProvider: Record<string, unknown> = {
      ...prior,
      engine: configure.engine,
      models: Object.fromEntries(
        models.map((model) => [
          model,
          Object.prototype.hasOwnProperty.call(retainedModels, model)
            ? retainedModels[model]
            : {},
        ]),
      ),
    };
    if (baseUrl === null) delete updatedProvider.base_url;
    else if (typeof baseUrl === "string" && baseUrl.length > 0)
      updatedProvider.base_url = baseUrl;
    Object.defineProperty(providers, id, {
      enumerable: true,
      configurable: true,
      writable: true,
      value: updatedProvider,
    });
    await request(
      "/ai/config",
      {
        method: "POST",
        body: JSON.stringify({
          location: "user",
          config: { ...config, providers },
        }),
        headers: { "Content-Type": "application/json" },
      },
      adapter,
    );
  } catch (error) {
    if (error instanceof Error && error.name === "AbortError") throw error;
    throw Object.assign(
      new Error(
        "Provider credentials were saved, but model configuration could not be saved. Refresh and retry the model update.",
      ),
      { cause: error },
    );
  }
}

/** Delete a configured AI provider and release its response body. */
export async function deleteAiProvider(
  id: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const response = await apiFetch(
    `/ai/provider/${encodeURIComponent(id)}`,
    { method: "DELETE" },
    adapter,
  );
  try {
    if (!response.ok)
      throw new ApiError(response.status, await response.text());
  } finally {
    await discardResponse(response);
  }
}
