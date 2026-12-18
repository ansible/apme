import "@testing-library/jest-dom";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { catalogApiRef } from "@backstage/plugin-catalog-react";
import { TestApiProvider } from "@backstage/test-utils";
import { MemoryRouter, useLocation } from "react-router-dom";
import type { Violation } from "../../../common/types";
import {
  useApmeProjectContext,
  type ApmeProjectContext,
} from "../../hooks/useApmeProjectContext";
import { MOCK_PROJECTS } from "../../api/mock/fixtures";
import { DependenciesTab, eeBuilderGuidance } from "./DependenciesTab";

const mockTemplatesRoute = jest.fn();
const eeBuilderRoute = jest.fn(
  ({ namespace, templateName }: { namespace: string; templateName: string }) =>
    `/create/templates/${namespace}/${templateName}`,
);
const eeBuilderLocation =
  "/create/templates/default/ansible-execution-environment-builder-start-from-scratch";
const mockGetEntityByRef = jest.fn();
jest.mock("@backstage/frontend-plugin-api", () => ({
  ...jest.requireActual("@backstage/frontend-plugin-api"),
  useRouteRef: () => mockTemplatesRoute(),
}));

jest.mock("../../hooks/useApmeProjectContext", () => ({
  useApmeProjectContext: jest.fn(),
}));
const mockAcknowledged = jest.fn(() => false);
let mockChanged: (() => void) | undefined;
const mockAcknowledge = jest.fn(() => {
  mockChanged?.();
  return Promise.resolve();
});
jest.mock("../../hooks/useViolationAcknowledge", () => ({
  useViolationAcknowledge: (_project: string, onChanged: () => void) => {
    mockChanged = onChanged;
    return {
      acknowledge: mockAcknowledge,
      unacknowledge: jest.fn(),
      acknowledgingId: null,
      isAcknowledged: mockAcknowledged,
    };
  },
}));
jest.mock("../ViolationDetailModal", () => ({
  ViolationDetailModal: ({
    title,
    onClose,
    onAcknowledge,
    violations,
  }: {
    title: string;
    onClose: () => void;
    onAcknowledge: (violation: Violation) => Promise<void>;
    violations: Violation[];
  }) => (
    <div role="dialog" aria-label={title}>
      <button onClick={onClose}>Close findings</button>
      <button
        onClick={() => {
          void onAcknowledge(violations[0]);
        }}
      >
        Acknowledge finding
      </button>
    </div>
  ),
}));

function Location() {
  const { pathname, search } = useLocation();
  return <output data-testid="location">{pathname + search}</output>;
}

function wizardFormData() {
  const location = new URL(
    screen.getByTestId("location").textContent!,
    "http://localhost",
  );
  return JSON.parse(location.searchParams.get("formData")!);
}

describe("DependenciesTab", () => {
  let state: ApmeProjectContext;
  const violation: Violation = {
    id: 1,
    rule_id: "R108",
    level: "high",
    message: "Dependency needs updating",
    file: "tasks/main.yml",
    line: 1,
    remediation_class: 3,
    validator_source: "collection_health",
    path: "community.general",
  };
  const pythonViolation: Violation = {
    ...violation,
    id: 2,
    rule_id: "CVE-1",
    validator_source: "dep_audit",
    message: "requests==1.0 is vulnerable",
    file: "requirements.txt",
  };
  beforeEach(() => {
    jest.clearAllMocks();
    mockTemplatesRoute.mockReturnValue(undefined);
    mockGetEntityByRef.mockResolvedValue({ kind: "Template" });
    mockAcknowledged.mockReturnValue(false);
    state = {
      repoUrl: null,
      branch: "main",
      project: { ...MOCK_PROJECTS[0] },
      violations: [],
      rulesById: new Map(),
      dependencies: null,
      loading: false,
      violationsLoading: false,
      dependenciesLoading: false,
      error: undefined,
      refresh: jest.fn(),
      refreshViolations: jest.fn(),
      registerAndScan: jest.fn(),
      registering: false,
      registerError: null,
    };
    (useApmeProjectContext as jest.Mock).mockImplementation(() => state);
  });
  const mount = () =>
    render(
      <TestApiProvider
        apis={[[catalogApiRef, { getEntityByRef: mockGetEntityByRef }]]}
      >
        <MemoryRouter>
          <DependenciesTab
            entity={{
              apiVersion: "backstage.io/v1alpha1",
              kind: "Component",
              metadata: { name: "repo" },
            }}
          />
          <Location />
        </MemoryRouter>
      </TestApiProvider>,
    );
  const dependencies = () => {
    state.dependencies = {
      ansible_core_version: "2.18",
      collections: [
        {
          fqcn: "community.general",
          version: "9.0",
          source: "specified",
          license: "GPL-3.0-or-later",
          license_status: "open-source",
        },
        {
          fqcn: "ansible.posix",
          version: "1.5",
          source: "learned",
          repository: "validated",
        },
      ],
      python_packages: [
        {
          name: "requests",
          version: "1.0",
          license: "Apache-2.0",
          license_status: "open-source",
        },
        {
          name: "safe-package",
          version: "2.0",
          license: "LicenseRef-Acme",
          license_status: "proprietary",
        },
      ],
      requirements_files: [],
      dependency_tree: "",
    };
    state.violations = [violation, pythonViolation];
  };

  it("refreshes the displayed scan dependencies on request", () => {
    dependencies();
    mount();
    fireEvent.click(
      screen.getByRole("button", { name: "Refresh dependencies" }),
    );
    expect(state.refresh).toHaveBeenCalledTimes(1);
  });

  it.each(["loading", "dependenciesLoading", "violationsLoading"] as const)(
    "shows progress during %s",
    (key) => {
      state[key] = true;
      mount();
      expect(screen.getByRole("progressbar")).toBeInTheDocument();
    },
  );

  it("shows the unavailable state for connection failures", () => {
    state.error = new Error("Failed to connect to APME: fetch failed");
    mount();
    expect(screen.getByText("APME unavailable")).toBeInTheDocument();
  });

  it("offers a scan and routes it to the Quality dependency view", () => {
    state.project = null;
    mount();
    expect(screen.getByText("No quality scans yet")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Scan" }));
    expect(screen.getByTestId("location")).toHaveTextContent("tab=quality");
    expect(screen.getByTestId("location")).toHaveTextContent(
      "category=dependencies",
    );
  });

  it("distinguishes missing dependency data from a successful empty result", () => {
    const { unmount } = mount();
    expect(
      screen.getByText("Run a quality scan to discover dependencies."),
    ).toBeInTheDocument();
    unmount();
    dependencies();
    state.dependencies!.collections = [];
    state.dependencies!.python_packages = [];
    mount();
    expect(screen.getByText("No collections detected")).toBeInTheDocument();
    expect(screen.getByText("No Python packages detected")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Build execution environment" }),
    ).not.toBeInTheDocument();
  });

  it("opens Portal EE Builder with every collection and Python package from the scan", async () => {
    dependencies();
    mockTemplatesRoute.mockReturnValue(eeBuilderRoute);
    state.dependencies!.collections.push({
      fqcn: "namespace.transitive",
      version: "",
      source: "dependency",
    });
    state.dependencies!.python_packages.push({ name: "unpinned", version: "" });
    mount();

    fireEvent.click(
      await screen.findByRole("button", {
        name: "Build execution environment",
      }),
    );

    expect(eeBuilderRoute).toHaveBeenCalledWith({
      namespace: "default",
      templateName: "ansible-execution-environment-builder-start-from-scratch",
    });
    expect(screen.getByTestId("location")).toHaveTextContent(eeBuilderLocation);
    expect(wizardFormData()).toEqual({
      collections: [
        { name: "community.general", version: "9.0" },
        { name: "ansible.posix", version: "1.5" },
        { name: "namespace.transitive" },
      ],
      advancedConfiguration: {
        specifyRequirements: true,
        pythonRequirements: ["requests==1.0", "safe-package==2.0", "unpinned"],
      },
      publishAndBuild: {
        publishToSCM: true,
        buildExecutionEnvironment: true,
      },
    });
  });

  it("hides the build action when Portal Templates is unavailable", () => {
    dependencies();
    mount();
    expect(
      screen.queryByRole("button", { name: "Build execution environment" }),
    ).not.toBeInTheDocument();
    expect(mockGetEntityByRef).not.toHaveBeenCalled();
  });

  it("hides the build action when the EE template is unavailable", async () => {
    dependencies();
    mockTemplatesRoute.mockReturnValue(eeBuilderRoute);
    mockGetEntityByRef.mockResolvedValue(undefined);
    mount();
    await waitFor(() =>
      expect(mockGetEntityByRef).toHaveBeenCalledWith(
        "template:default/ansible-execution-environment-builder-start-from-scratch",
      ),
    );
    expect(
      screen.queryByRole("button", { name: "Build execution environment" }),
    ).not.toBeInTheDocument();
  });

  it("recovers from a rejected catalog lookup instead of hiding the action", async () => {
    dependencies();
    mockTemplatesRoute.mockReturnValue(eeBuilderRoute);
    mockGetEntityByRef
      .mockRejectedValueOnce(new Error("catalog unavailable"))
      .mockResolvedValue({ kind: "Template" });
    mount();

    fireEvent.click(
      await screen.findByRole("button", { name: "Retry template lookup" }),
    );

    fireEvent.click(
      await screen.findByRole("button", {
        name: "Build execution environment",
      }),
    );
    expect(mockGetEntityByRef).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("location")).toHaveTextContent(eeBuilderLocation);
  });

  it("does not pin the scanner's ansible-core as a Python requirement", async () => {
    dependencies();
    mockTemplatesRoute.mockReturnValue(eeBuilderRoute);
    state.dependencies!.python_packages.unshift(
      { name: "ansible-core", version: "2.18.3" },
      { name: "Ansible_Core", version: "2.17.0" },
    );
    mount();

    fireEvent.click(
      await screen.findByRole("button", {
        name: "Build execution environment",
      }),
    );

    expect(wizardFormData().advancedConfiguration.pythonRequirements).toEqual([
      "requests==1.0",
      "safe-package==2.0",
    ]);
  });

  it("hands off a Python-only inventory to the wizard", async () => {
    dependencies();
    state.dependencies!.collections = [];
    mockTemplatesRoute.mockReturnValue(eeBuilderRoute);
    mount();

    fireEvent.click(
      await screen.findByRole("button", {
        name: "Build execution environment",
      }),
    );

    expect(wizardFormData()).toEqual({
      collections: [],
      advancedConfiguration: {
        specifyRequirements: true,
        pythonRequirements: ["requests==1.0", "safe-package==2.0"],
      },
      publishAndBuild: {
        publishToSCM: true,
        buildExecutionEnvironment: true,
      },
    });
  });

  describe("eeBuilderGuidance", () => {
    it("warns about collection sources and Python pins", () => {
      dependencies();
      expect(eeBuilderGuidance(state.dependencies!)).toBe(
        "Private or Git collections may need an install source in the wizard. " +
          "Python pins are name and version only; private packages may need the builder's package index.",
      );
    });

    it("covers Python-only inventories", () => {
      dependencies();
      const pythonOnly = { ...state.dependencies!, collections: [] };
      expect(eeBuilderGuidance(pythonOnly)).toBe(
        "Python pins are name and version only; private packages may need the builder's package index.",
      );
    });

    it("notes that the base image selects the ansible-core runtime", () => {
      dependencies();
      const withCore = {
        ...state.dependencies!,
        python_packages: [
          { name: "ansible-core", version: "2.18.3" },
          { name: "requests", version: "1.0" },
        ],
      };
      expect(eeBuilderGuidance(withCore)).toBe(
        "Private or Git collections may need an install source in the wizard. " +
          "Python pins are name and version only; private packages may need the builder's package index. " +
          "ansible-core is not pinned; the base image selects the Ansible runtime.",
      );
    });

    it("returns no guidance for an empty inventory", () => {
      dependencies();
      expect(
        eeBuilderGuidance({
          ...state.dependencies!,
          collections: [],
          python_packages: [],
        }),
      ).toBe("");
    });
  });

  it("renders both dependency tables with licenses and distinct finding labels", () => {
    dependencies();
    state.dependencies!.collections.push({
      fqcn: "namespace.transitive",
      version: "1.0",
      source: "dependency",
      license: "MIT",
    });
    mount();
    expect(screen.getByText("Collections (3)")).toBeInTheDocument();
    expect(screen.getByText("Python packages (2)")).toBeInTheDocument();
    expect(screen.getByText("community.general")).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "requests" })).toBeInTheDocument();
    expect(screen.getByText("Declared")).toHaveStyle({ color: "#21683b" });
    expect(screen.getByText("Detected")).toHaveStyle({ color: "#963e00" });
    expect(screen.getByText("Dependency")).toHaveStyle({ color: "#155fa9" });
    expect(screen.getByText("Validated")).toBeInTheDocument();
    expect(
      screen.getAllByRole("columnheader", { name: "License" }),
    ).toHaveLength(2);
    expect(screen.getByText("GPL-3.0-or-later")).toBeInTheDocument();
    expect(screen.getByText("Apache-2.0")).toBeInTheDocument();
    expect(screen.getByText("Not recorded")).toBeInTheDocument();
    expect(screen.getByText("LicenseRef-Acme")).toHaveAttribute(
      "title",
      "This dependency is not open source. Review its license with legal before use.",
    );
    expect(
      screen.getByRole("columnheader", { name: "Review findings" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("columnheader", { name: "CVEs" }),
    ).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole("button", { name: "quality scan" }), {
      key: "Enter",
    });
    expect(screen.getByTestId("location")).toHaveTextContent("tab=quality");
  });

  it("shows the recorded Python dependencies as a diagram and as text", async () => {
    dependencies();
    const tree = "requests v1.0\n└── certifi v2025.1.31";
    state.dependencies!.dependency_tree = tree;
    mount();
    const diagram = await screen.findByRole("region", {
      name: "Dependency graph visualization",
    });
    expect(diagram.querySelectorAll("path.graph-edge.dependency")).toHaveLength(
      1,
    );
    fireEvent.click(screen.getByRole("button", { name: "Text tree" }));
    expect(
      screen.getByRole("region", { name: "Recorded dependency tree" })
        .textContent,
    ).toBe(tree);
  });

  it("opens collection findings using the keyboard and refreshes only after the dialog closes", () => {
    dependencies();
    mount();
    const row = screen
      .getByText("community.general")
      .closest("tr") as HTMLElement;
    fireEvent.keyDown(within(row).getByRole("button"), { key: " " });
    const dialog = screen.getByRole("dialog", {
      name: "community.general 9.0",
    });
    fireEvent.click(within(dialog).getByText("Acknowledge finding"));
    expect(mockAcknowledge).toHaveBeenCalledWith(violation);
    expect(state.refreshViolations).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByText("Close findings"));
    expect(state.refreshViolations).toHaveBeenCalledTimes(1);
  });

  it("opens Python findings and immediately refreshes changes made outside a dialog", () => {
    dependencies();
    mount();
    act(() => {
      mockChanged?.();
    });
    expect(state.refreshViolations).toHaveBeenCalledTimes(1);
    const row = screen
      .getByRole("cell", { name: "requests" })
      .closest("tr") as HTMLElement;
    fireEvent.click(within(row).getByRole("button"));
    expect(
      screen.getByRole("dialog", { name: "requests" }),
    ).toBeInTheDocument();
  });

  it("does not count acknowledged findings as active violations", () => {
    dependencies();
    mockAcknowledged.mockReturnValue(true);
    mount();
    const row = screen
      .getByText("community.general")
      .closest("tr") as HTMLElement;
    expect(within(row).queryByRole("button")).not.toBeInTheDocument();
  });
});
