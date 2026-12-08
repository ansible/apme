import { createExternalRouteRef } from "@backstage/frontend-plugin-api";

export const apmeTemplatesRouteRef = createExternalRouteRef({
  defaultTarget: "portal-scaffolder.root",
});
