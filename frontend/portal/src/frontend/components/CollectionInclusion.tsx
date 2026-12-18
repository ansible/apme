/* Copyright Red Hat. Licensed under the Apache License, Version 2.0. */
import { Tooltip } from "@material-ui/core";
import { collectionInclusion } from "@apme/ui-workflow";
import { useApmeColorTokens } from "../hooks/useApmeColorTokens";

export function CollectionInclusion({ source }: Readonly<{ source: string }>) {
  const colors = useApmeColorTokens().dependencySource;
  const inclusion = collectionInclusion(source);
  if (!inclusion) return <>Unknown</>;
  const color = colors[source];

  return (
    <Tooltip title={inclusion.description}>
      <span
        tabIndex={0}
        style={{
          borderRadius: 10,
          padding: "2px 7px",
          fontSize: 11,
          backgroundColor: color?.background,
          color: color?.text,
        }}
      >
        {inclusion.label}
      </span>
    </Tooltip>
  );
}
