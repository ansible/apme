import { createExternalRouteRef } from "@backstage/frontend-plugin-api";

export const apmeEeBuilderRouteRef = createExternalRouteRef({
  defaultTarget: "scaffolder.selectedTemplate",
  params: ["namespace", "templateName"],
});
