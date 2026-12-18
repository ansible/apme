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

import { useState } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import { Box, Button, Typography } from "@material-ui/core";
import { useApi, useApiHolder } from "@backstage/core-plugin-api";
import { scmAuthApiRef } from "@backstage/integration-react";
import { catalogApiRef } from "@backstage/plugin-catalog-react";
import { portalOperationsApiRef } from "@ansible/portal-extension-api";
import { resolveEntityWorkflowReturnPath } from "@ansible/portal-extension-host/alpha";
import { apmeQualityScanOperation } from "../../../common/operations";
import { apmeApiRef } from "../../api";
import { isGitRepositoryEntity } from "../../utils/isGitRepositoryEntity";
import { resolveScanScmToken } from "../../utils/resolveScanScmToken";
import { toError } from "../../utils/toError";

type ScanState =
  | { status: "idle" }
  | { status: "starting" }
  | { status: "done" }
  | { status: "error"; error: Error };

/**
 * Acquires caller SCM credentials when the scan needs them. Projects with a
 * stored token and publicly readable repositories skip the extra sign-in.
 */
export function ApmeScanWorkflowPage() {
  const { entityRef = "" } = useParams<{ entityRef: string }>();
  const location = useLocation();
  const navigate = useNavigate();
  const apiHolder = useApiHolder();
  const catalog = useApi(catalogApiRef);
  const apmeApi = useApi(apmeApiRef);
  const operations = useApi(portalOperationsApiRef);
  const scmAuthApi = apiHolder.get(scmAuthApiRef);
  const [state, setState] = useState<ScanState>({ status: "idle" });
  const returnTo = resolveEntityWorkflowReturnPath(
    new URLSearchParams(location.search).get("returnTo"),
  );

  const startScan = async () => {
    if (state.status === "starting") return;
    setState({ status: "starting" });
    try {
      if (!entityRef) {
        throw new Error("Repository reference is required");
      }
      const entity = await catalog.getEntityByRef(entityRef);
      if (!entity) {
        throw new Error("Repository not found");
      }
      if (!isGitRepositoryEntity(entity)) {
        throw new Error("Quality scan requires a Git repository");
      }
      const scmToken = await resolveScanScmToken(entity, apmeApi, scmAuthApi);
      await operations.execute(apmeQualityScanOperation.id, {
        subject: { entityRef },
        ...(scmToken ? { input: { scmToken } } : {}),
      });
      setState({ status: "done" });
    } catch (error) {
      setState({ status: "error", error: toError(error) });
    }
  };

  return (
    <Box padding={3} maxWidth={640}>
      <Typography variant="h6" gutterBottom>
        Scan for quality issues
      </Typography>
      {(state.status === "idle" || state.status === "error") && (
        <Button
          variant="contained"
          color="primary"
          onClick={() => void startScan()}
        >
          {state.status === "error" ? "Try again" : "Start scan"}
        </Button>
      )}
      {state.status === "starting" && (
        <Typography role="status">Starting scan…</Typography>
      )}
      {state.status === "error" && (
        <Typography role="alert" color="error">
          {state.error.message}
        </Typography>
      )}
      {state.status === "done" && (
        <>
          <Typography role="status" gutterBottom>
            Scan started.
          </Typography>
          {returnTo ? (
            <Button variant="outlined" onClick={() => navigate(returnTo)}>
              Return
            </Button>
          ) : null}
        </>
      )}
    </Box>
  );
}
