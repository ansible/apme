/*
 * Copyright Red Hat
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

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
