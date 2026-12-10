import type { IncomingHttpHeaders } from "node:http";
import {
  HttpAuthService,
  LoggerService,
  PermissionsService,
} from "@backstage/backend-plugin-api";
import type { BackstageCredentials } from "@backstage/backend-plugin-api";
import { Config } from "@backstage/config";
import type {
  ProjectOperationAuthorizer,
  RepositoryOperationAuthorizer,
} from "./projectOperationAuthorization";
import { IApmeService } from "../common/index";
import { ApmePortalSettingsStore } from "./apmePortalSettingsStore";

/** Headers + optional body — avoids dual `@types/express` Request mismatches. */
export type ApmeHttpRequest = {
  headers: IncomingHttpHeaders;
  body?: unknown;
};

export interface RouterOptions {
  apmeService: IApmeService;
  logger: LoggerService;
  httpAuth: HttpAuthService;
  rootConfig: Config;
  portalSettingsStore?: ApmePortalSettingsStore;
  permissions: PermissionsService;
  /** Missing authorizer denies interactive workflow traffic. */
  authorizeProjectOperation?: ProjectOperationAuthorizer;
  /** Authorizes a catalog repository before SCM metadata lookup or registration. */
  authorizeRepositoryOperation?: RepositoryOperationAuthorizer;
  /** Dedicated host policy: entitlement, repository access and destructive permission.
   * Omission denies project deletion; scan authorization never grants deletion.
   */
  authorizeProjectDeletion?: (
    projectId: string,
    credentials: BackstageCredentials,
  ) => Promise<void>;
}
