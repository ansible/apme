import { useCallback } from "react";
import { createApiRef, useApiHolder } from "@backstage/core-plugin-api";
/**
 * Temporary dependency on the Portal content-management API until the SDK
 * exposes a catalog refresh contract.
 */
export const gitRepositoriesCatalogApiRef = createApiRef<{
  invalidateCatalogCache(): void;
}>({ id: "plugin.rhaap.git-repositories.catalog" });

/** Invalidate self-service Git Repositories catalog cache when host is loaded. */
export function useInvalidateGitRepositoriesCatalog(): () => void {
  const holder = useApiHolder();
  return useCallback(() => {
    holder.get(gitRepositoriesCatalogApiRef)?.invalidateCatalogCache();
  }, [holder]);
}
