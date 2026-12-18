/* Copyright Red Hat. Licensed under the Apache License, Version 2.0. */
import { useMemo, useState } from "react";
import { Alert, Button, Flex, Text } from "@backstage/ui";
import type { ProjectDependencies } from "@apme/client";
import { GraphVisualization } from "./GraphVisualization";
import { dependencyGraph } from "./dependencyGraph";

/** Displays an interactive diagram and the recorded Python dependency tree. */
export function DependencyDiagram({
  dependencies,
}: {
  dependencies: ProjectDependencies;
}) {
  const [view, setView] = useState<"diagram" | "text">("diagram");
  const { graph, truncated, hasRecordedTree } = useMemo(
    () => dependencyGraph(dependencies),
    [dependencies],
  );
  const showText = view === "text" && Boolean(dependencies.dependency_tree);
  return (
    <Flex direction="column" gap="3" role="region" aria-label="Dependency tree">
      <Text as="h4" variant="title-x-small">
        Dependency tree
      </Text>
      <Flex gap="2" role="group" aria-label="Dependency tree presentation">
        <Button
          size="small"
          variant={showText ? "secondary" : "primary"}
          aria-pressed={!showText}
          onPress={() => setView("diagram")}
        >
          Diagram
        </Button>
        {dependencies.dependency_tree && (
          <Button
            size="small"
            variant={showText ? "primary" : "secondary"}
            aria-pressed={showText}
            onPress={() => setView("text")}
          >
            Text tree
          </Button>
        )}
      </Flex>
      {truncated && (
        <Alert
          status="warning"
          title="Large dependency graph"
          description="The diagram is limited to 500 packages and 2,000 relationships. The recorded text tree and inventory remain available."
        />
      )}
      {!showText && !hasRecordedTree && graph.nodes.length > 0 && (
        <Text>
          No dependency relationships were recorded. Installed packages are
          shown without connections.
        </Text>
      )}
      {showText ? (
        <pre
          tabIndex={0}
          role="region"
          aria-label="Recorded dependency tree"
          style={{
            maxHeight: "32rem",
            overflow: "auto",
            margin: 0,
            padding: 16,
            background: "var(--bui-bg-neutral-2, light-dark(#f7f7f7, #161b22))",
            borderRadius: 4,
          }}
        >
          {dependencies.dependency_tree}
        </pre>
      ) : graph.nodes.length ? (
        <GraphVisualization data={graph} variant="dependencies" />
      ) : (
        <Text>
          No dependency packages recorded. Run a check to collect dependencies.
        </Text>
      )}
    </Flex>
  );
}
