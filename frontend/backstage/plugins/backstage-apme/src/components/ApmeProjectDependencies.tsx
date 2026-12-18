/* Copyright Red Hat. Licensed under the Apache License, Version 2.0. */
import { ApmeButton as Button } from "./layout";
import { ApmeTable } from "./layout";
import { lazy, Suspense, useCallback, useState } from "react";
import {
  Cell,
  Column,
  Flex,
  Row,
  SearchField,
  TableBody,
  TableHeader,
  Text,
} from "@backstage/ui";
import { getProjectDependencies } from "@apme/client";
import type { ApmeApiAdapter } from "@apme/client/transport";
import {
  collectionInclusion,
  collectionRepositoryLabel,
} from "@apme/ui-workflow";
import {
  dependencySourceColor,
  licenseStatusColor,
} from "@apme/ui-workflow/colors";
import { DataStatus, PageControls } from "./DataStatus";
import { useLoad } from "./useLoad";
import { DependencyFindings } from "./DependencyFindings";
import { ApmeProjectSbom } from "./ApmeProjectSbom";

const DependencyDiagram = lazy(() =>
  import("@apme/ui-workflow/graph").then((module) => ({
    default: module.DependencyDiagram,
  })),
);

export interface ApmeProjectDependenciesProps {
  projectId: string;
  adapter: ApmeApiAdapter;
  canAcknowledge?: boolean;
}

export function ApmeProjectDependencies(props: ApmeProjectDependenciesProps) {
  return <ApmeProjectDependenciesContent key={props.projectId} {...props} />;
}

/**
 * License cell that flags non-open-source dependencies in red.
 *
 * Legal review is required before adopting a dependency whose license the
 * gateway classified as proprietary; unknown/unrecorded licenses stay neutral
 * because they are a metadata gap rather than a verdict.
 */
function LicenseCell(props: { license?: string; licenseStatus?: string }) {
  const label = props.license || "Not recorded";
  const color = licenseStatusColor(props.licenseStatus);
  if (!color) {
    return <span>{label}</span>;
  }
  return (
    <span
      style={{ color, fontWeight: 600 }}
      title="This dependency is not open source. Review its license with legal before use."
    >
      {label}
    </span>
  );
}

function ApmeProjectDependenciesContent({
  projectId,
  adapter,
  canAcknowledge = false,
}: ApmeProjectDependenciesProps) {
  const [search, setSearch] = useState("");
  const [collectionOffset, setCollectionOffset] = useState(0);
  const [pythonOffset, setPythonOffset] = useState(0);
  const load = useCallback(
    () => getProjectDependencies(projectId, adapter),
    [projectId, adapter],
  );
  const state = useLoad(load);
  const dependencies = state.value;
  const query = search.trim().toLowerCase();
  const collections =
    dependencies?.collections
      .map((item) => ({
        ...item,
        repositoryLabel: collectionRepositoryLabel(item.repository),
        inclusion: collectionInclusion(item.source),
      }))
      .filter((item) =>
        [
          item.fqcn,
          item.version,
          item.repositoryLabel,
          item.inclusion?.label ?? "Unknown",
          item.license,
          item.supplier,
        ]
          .join(" ")
          .toLowerCase()
          .includes(query),
      ) ?? [];
  const packages =
    dependencies?.python_packages.filter((item) =>
      `${item.name} ${item.version} ${item.license ?? ""} ${item.supplier ?? ""}`
        .toLowerCase()
        .includes(query),
    ) ?? [];
  return (
    <Flex className="apme-ui" direction="column" gap="4">
      <Flex justify="between" align="center">
        <Text as="h3" variant="title-small">
          Project dependencies
        </Text>
        <Button
          variant="secondary"
          onPress={state.reload}
          isDisabled={state.loading}
        >
          Refresh dependencies
        </Button>
      </Flex>
      <DataStatus {...state} subject="dependencies" />
      <ApmeProjectSbom projectId={projectId} adapter={adapter} />
      {dependencies && (
        <>
          <Text>
            Ansible Core: {dependencies.ansible_core_version || "Not recorded"}
          </Text>
          <SearchField
            label="Search dependencies"
            value={search}
            onChange={(value) => {
              setSearch(value);
              setCollectionOffset(0);
              setPythonOffset(0);
            }}
          />
          <DependencyFindings
            projectId={projectId}
            adapter={adapter}
            canAcknowledge={canAcknowledge}
          >
            {(renderFindings) => (
              <>
                <Text as="h4" variant="title-x-small">
                  Collections ({collections.length})
                </Text>
                <ApmeTable aria-label="Project collections">
                  <TableHeader>
                    <Column isRowHeader>Collection</Column>
                    <Column>Version</Column>
                    <Column>Source</Column>
                    <Column>Included via</Column>
                    <Column>License</Column>
                    <Column>Supplier</Column>
                    <Column>Review findings</Column>
                  </TableHeader>
                  <TableBody
                    items={collections
                      .slice(collectionOffset, collectionOffset + 25)
                      .map((item, id) => ({
                        ...item,
                        id,
                      }))}
                    renderEmptyState={() =>
                      search
                        ? "No matching collections."
                        : "No collections recorded. Run a check to discover dependencies."
                    }
                  >
                    {(item) => (
                      <Row id={item.id}>
                        <Cell>{item.fqcn}</Cell>
                        <Cell>{item.version}</Cell>
                        <Cell>{item.repositoryLabel}</Cell>
                        <Cell>
                          <span
                            style={{
                              color: dependencySourceColor(item.source),
                            }}
                            title={item.inclusion?.description}
                          >
                            {item.inclusion?.label ?? "Unknown"}
                          </span>
                        </Cell>
                        <Cell>
                          <LicenseCell
                            license={item.license}
                            licenseStatus={item.license_status}
                          />
                        </Cell>
                        <Cell>{item.supplier || "Not recorded"}</Cell>
                        <Cell>{renderFindings("collection", item.fqcn)}</Cell>
                      </Row>
                    )}
                  </TableBody>
                </ApmeTable>
                <PageControls
                  offset={collectionOffset}
                  size={25}
                  busy={false}
                  hasNext={collectionOffset + 25 < collections.length}
                  onChange={setCollectionOffset}
                  subject="collections"
                />
                <Text as="h4" variant="title-x-small">
                  Python packages ({packages.length})
                </Text>
                <ApmeTable aria-label="Project Python packages">
                  <TableHeader>
                    <Column isRowHeader>Package</Column>
                    <Column>Version</Column>
                    <Column>License</Column>
                    <Column>Supplier</Column>
                    <Column>CVEs</Column>
                  </TableHeader>
                  <TableBody
                    items={packages
                      .slice(pythonOffset, pythonOffset + 25)
                      .map((item, id) => ({
                        ...item,
                        id,
                      }))}
                    renderEmptyState={() =>
                      search
                        ? "No matching Python packages."
                        : "No Python packages recorded."
                    }
                  >
                    {(item) => (
                      <Row id={item.id}>
                        <Cell>{item.name}</Cell>
                        <Cell>{item.version}</Cell>
                        <Cell>
                          <LicenseCell
                            license={item.license}
                            licenseStatus={item.license_status}
                          />
                        </Cell>
                        <Cell>{item.supplier || "Not recorded"}</Cell>
                        <Cell>{renderFindings("python", item.name)}</Cell>
                      </Row>
                    )}
                  </TableBody>
                </ApmeTable>
                <PageControls
                  offset={pythonOffset}
                  size={25}
                  busy={false}
                  hasNext={pythonOffset + 25 < packages.length}
                  onChange={setPythonOffset}
                  subject="Python packages"
                />
                {dependencies.requirements_files.length > 0 && (
                  <section aria-label="Requirements files">
                    <Text as="h4" variant="title-x-small">
                      Requirements files
                    </Text>
                    <ul>
                      {dependencies.requirements_files.map((file) => (
                        <li key={file}>{file}</li>
                      ))}
                    </ul>
                  </section>
                )}
              </>
            )}
          </DependencyFindings>
          <Suspense
            fallback={<Text role="status">Loading dependency graph…</Text>}
          >
            <DependencyDiagram dependencies={dependencies} />
          </Suspense>
        </>
      )}
    </Flex>
  );
}
