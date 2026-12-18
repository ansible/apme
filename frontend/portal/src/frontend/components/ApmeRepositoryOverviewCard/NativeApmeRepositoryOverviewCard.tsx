/* Copyright Red Hat. Licensed under the Apache License, Version 2.0. */
import { stringifyEntityRef, type Entity } from "@backstage/catalog-model";
import { useSearchParams } from "react-router-dom";
import { ApmeOverviewScanButton } from "./ApmeOverviewScanButton";
import { ApmeRepositoryOverviewCard } from "./ApmeRepositoryOverviewCard";

export function NativeApmeRepositoryOverviewCard({
  entity,
  qualityTabId,
  historyTabId,
  openDetails,
}: Readonly<{
  entity: Entity;
  qualityTabId: string;
  historyTabId: string;
  openDetails?: () => void;
}>) {
  const [params, setParams] = useSearchParams();

  function openTab(tabId: string, scanId?: string) {
    const next = new URLSearchParams(params);
    next.set("tab", tabId);
    next.delete("category");
    next.delete("rule");
    if (scanId) next.set("activity", scanId);
    else next.delete("activity");
    setParams(next, { replace: true });
  }

  const openQuality = () => openTab(qualityTabId);

  return (
    <ApmeRepositoryOverviewCard
      context={{ entity }}
      onOpenQuality={openQuality}
      onOpenLatestScan={(scanId) => {
        openTab(historyTabId, scanId);
        openDetails?.();
      }}
      navigationDisabled={!openDetails}
      scanAction={
        openDetails && (
          <ApmeOverviewScanButton
            key={stringifyEntityRef(entity)}
            entity={entity}
            onScanAccepted={openQuality}
          />
        )
      }
    />
  );
}
