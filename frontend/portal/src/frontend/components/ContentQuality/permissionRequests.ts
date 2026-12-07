import type { BasicPermission } from "@backstage/plugin-permission-common";

/** Request value for the repository-view policy owned by Content Management. */
export const gitRepositoriesViewPermission: BasicPermission = {
  type: "basic",
  name: "ansible.git-repositories.view",
  attributes: {},
};
