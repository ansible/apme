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

import "@testing-library/jest-dom";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { TestApiProvider } from "@backstage/test-utils";
import { scmAuthApiRef } from "@backstage/integration-react";
import { catalogApiRef } from "@backstage/plugin-catalog-react";
import { portalOperationsApiRef } from "@ansible/portal-extension-api";
import type { Entity } from "@backstage/catalog-model";
import { apmeApiRef, type ApmeApi } from "../../api";
import { ApmeScanWorkflowPage } from "./ApmeScanWorkflowPage";

jest.mock("@ansible/portal-extension-host/alpha", () => ({
  resolveEntityWorkflowReturnPath: jest.fn(() => undefined),
}));

const entity: Entity = {
  apiVersion: "backstage.io/v1alpha1",
  kind: "Component",
  metadata: {
    name: "repo",
    annotations: {
      "backstage.io/source-location": "url:https://github.com/acme/repo",
      "ansible.io/registration-method": "manual",
    },
  },
  spec: {
    type: "git-repository",
    repository_default_branch: "main",
  },
};

function renderPage(
  apis: Array<readonly [unknown, unknown]>,
  pageEntity: Entity = entity,
) {
  const getEntityByRef = jest.fn(async () => pageEntity);
  return render(
    <TestApiProvider
      apis={[[catalogApiRef, { getEntityByRef }], ...apis] as never}
    >
      <MemoryRouter initialEntries={["/apme/quality-scan/repo"]}>
        <Routes>
          <Route
            path="/apme/quality-scan/:entityRef"
            element={<ApmeScanWorkflowPage />}
          />
        </Routes>
      </MemoryRouter>
    </TestApiProvider>,
  );
}

describe("ApmeScanWorkflowPage", () => {
  it("skips caller SCM authentication when the project has a stored token", async () => {
    const execute = jest.fn(async () => ({}));
    const getCredentials = jest.fn();
    const getProjectByRepoUrl = jest.fn(async () => ({
      id: "proj-1",
      has_scm_token: true,
    }));

    renderPage([
      [portalOperationsApiRef, { execute }],
      [apmeApiRef, { getProjectByRepoUrl } as unknown as ApmeApi],
      [scmAuthApiRef, { getCredentials }],
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Start scan" }));

    expect(await screen.findByText("Scan started.")).toBeInTheDocument();
    expect(getProjectByRepoUrl).toHaveBeenCalledWith(
      "https://github.com/acme/repo",
      "main",
      { checkPublicAccess: true },
    );
    expect(getCredentials).not.toHaveBeenCalled();
    expect(execute).toHaveBeenCalledWith("apme.quality.scan", {
      subject: { entityRef: "repo" },
    });
  });

  it("starts a public repository scan without opening an SCM sign-in", async () => {
    const execute = jest.fn(async () => ({}));
    const getCredentials = jest.fn();
    const getProjectByRepoUrl = jest.fn(async () => ({
      id: "proj-1",
      has_scm_token: false,
      public_scm_access: true,
    }));
    renderPage([
      [portalOperationsApiRef, { execute }],
      [apmeApiRef, { getProjectByRepoUrl } as unknown as ApmeApi],
      [scmAuthApiRef, { getCredentials }],
    ]);
    fireEvent.click(screen.getByRole("button", { name: "Start scan" }));
    expect(await screen.findByText("Scan started.")).toBeInTheDocument();
    expect(getCredentials).not.toHaveBeenCalled();
    expect(execute).toHaveBeenCalledWith("apme.quality.scan", {
      subject: { entityRef: "repo" },
    });
  });

  it("passes the caller SCM token to the scan operation when integration fallback is needed", async () => {
    const execute = jest.fn(async () => ({}));
    const getCredentials = jest.fn(async () => ({
      token: "user-scm-token",
      headers: {},
    }));
    const getProjectByRepoUrl = jest.fn(async () => ({
      id: "proj-1",
      has_scm_token: false,
    }));

    renderPage([
      [portalOperationsApiRef, { execute }],
      [apmeApiRef, { getProjectByRepoUrl } as unknown as ApmeApi],
      [scmAuthApiRef, { getCredentials }],
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Start scan" }));

    expect(await screen.findByText("Scan started.")).toBeInTheDocument();
    expect(getCredentials).toHaveBeenCalledWith({
      url: "https://github.com/acme/repo",
    });
    expect(execute).toHaveBeenCalledWith("apme.quality.scan", {
      subject: { entityRef: "repo" },
      input: { scmToken: "user-scm-token" },
    });
  });

  it("blocks integration fallback scans when SCM authentication is unavailable", async () => {
    const execute = jest.fn(async () => ({}));
    const getProjectByRepoUrl = jest.fn(async () => ({
      id: "proj-1",
      has_scm_token: false,
    }));

    renderPage([
      [portalOperationsApiRef, { execute }],
      [apmeApiRef, { getProjectByRepoUrl } as unknown as ApmeApi],
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Start scan" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "SCM authentication is unavailable for this repository",
    );
    expect(execute).not.toHaveBeenCalled();
  });

  it("starts a scan without an SCM token when the repository has no gateway project", async () => {
    const execute = jest.fn(async () => ({}));
    const getCredentials = jest.fn(async () => ({ headers: {} }));
    const getProjectByRepoUrl = jest.fn(async () => null);

    renderPage([
      [portalOperationsApiRef, { execute }],
      [apmeApiRef, { getProjectByRepoUrl } as unknown as ApmeApi],
      [scmAuthApiRef, { getCredentials }],
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Start scan" }));

    expect(await screen.findByText("Scan started.")).toBeInTheDocument();
    expect(execute).toHaveBeenCalledWith("apme.quality.scan", {
      subject: { entityRef: "repo" },
    });
  });

  it("does not require caller authentication for non-manual repositories", async () => {
    const execute = jest.fn(async () => ({}));
    const getProjectByRepoUrl = jest.fn();
    const nonManualEntity = {
      ...entity,
      metadata: {
        ...entity.metadata,
        annotations: {
          "backstage.io/source-location": "url:https://github.com/acme/repo",
        },
      },
    };

    renderPage(
      [
        [portalOperationsApiRef, { execute }],
        [apmeApiRef, { getProjectByRepoUrl } as unknown as ApmeApi],
      ],
      nonManualEntity,
    );

    fireEvent.click(screen.getByRole("button", { name: "Start scan" }));

    expect(await screen.findByText("Scan started.")).toBeInTheDocument();
    expect(getProjectByRepoUrl).not.toHaveBeenCalled();
    expect(execute).toHaveBeenCalledWith("apme.quality.scan", {
      subject: { entityRef: "repo" },
    });
  });
});
