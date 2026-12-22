# Portal UI: Dependencies Tab

This guide explains the **Dependencies** tab of a project page in the Portal —
what every element means, where the data comes from, and why it is worth
looking at. It is written for users of the UI, not developers; implementation
references are linked at the end.

## What this tab answers

The Quality tab tells you what is wrong with *your* content. The Dependencies
tab tells you what your content *leans on* — and whether any of that is a
risk. A project can pass every lint and modernization rule and still break at
runtime because a collection it uses ships deprecated module options, or carry
a Python package with a published CVE.

The tab shows, for the latest quality scan of the repository:

- every **Ansible collection** the project uses, where it came from, and how
  it got included;
- every **Python package** in the scan's environment;
- the **license** of each dependency;
- open **review findings** (collections) and **CVEs** (Python packages)
  attached to each dependency;
- a **dependency tree** of the recorded environment.

## Where the data comes from

When a quality scan runs, the engine builds a session environment for your
project: it installs the collections your project declares or references,
plus the Python packages they need. After the scan, the engine reads back
*what actually installed* — collections with versions, licenses, and installer
provenance; Python packages from the environment — and records it as the
project's dependency manifest in the Gateway
([ADR-040](../../.sdlc/adrs/ADR-040-scan-metadata-enrichment.md)). The tab displays
that manifest; it does not install or contact anything itself.

Two consequences worth knowing:

- The list reflects the **latest scan**, not the current state of your
  repository. Change your `requirements.yml` and the tab still shows the old
  picture until the next scan runs. The header line "Discovered from latest
  quality scan · *timestamp*" tells you how fresh the data is; the underlined
  *quality scan* link jumps to the Quality tab filtered to the dependencies
  category, where you can start a new scan.
- **Refresh dependencies** re-fetches what the Gateway already has. It does
  not run a new scan.

Before any scan exists, the tab shows *No quality scans yet* with a **Scan**
button.

## The tab at a glance

![Dependencies tab overview with numbered callouts explained below](../images/screenshots/portal-dependencies-tab.svg)

> **TODO (screenshot):** the image above is a placeholder. Replace it with an
> annotated capture of the real tab — the placeholder's caption lists exactly
> which ten elements to capture and mark with callout numbers. The table
> below already documents each numbered element.

| # | Element | What it means |
|---|---------|---------------|
| 1 | Summary counts | Total collections and Python packages discovered by the latest scan |
| 2 | Build execution environment | Hands the dependency list to the EE Builder wizard (see below) |
| 3 | Refresh dependencies | Re-fetches the manifest from the Gateway; does not rescan |
| 4 | Scan provenance line | When the data was captured; links to the Quality tab's dependencies category |
| 5 | Collections table | One row per installed collection, worst findings first |
| 6 | Included-via pill | How the collection entered the project: Declared, Detected, or Dependency |
| 7 | License cell | Red text means the license is proprietary — see License |
| 8 | Review findings pill | Count of open findings for that collection; opens the findings modal |
| 9 | Python packages table | One row per Python package in the scan environment |
| 10 | Dependency tree | Recorded environment tree as a diagram or text |

## Header row

**Counts** — "N collections · M Python packages" totals everything the scan
recorded. This is the inventory's size at a glance; the two tables below
break it down.

**Build execution environment** — collects everything the tab knows into a
prefilled *Execution Environment Builder* wizard: collections (with versions)
and Python packages (as `name==version` pins) are passed over, and the wizard
opens with them already entered. `ansible-core` is deliberately *not* pinned,
because the base image you pick in the wizard supplies the Ansible runtime —
pinning the scanner's copy would override that choice. The button only
appears when the EE Builder template is available in the catalog.

**Refresh dependencies** — see above.

## The Collections table

One row per installed collection, sorted with the most open findings first.
Empty state: *No collections detected*.

| Column | Meaning |
|--------|---------|
| **FQCN** | Fully Qualified Collection Name, e.g. `community.general` — the collection's unique identity |
| **Version** | The version that the scan actually installed |
| **Source** | Where it was installed from: **Certified**, **Validated**, **Community**, or **Git** (see below) |
| **Included via** | How it entered the project: **Declared**, **Detected**, or **Dependency** (see below) |
| **License** | The collection's license, red when proprietary (see below) |
| **Review findings** | Open findings for this collection; a count pill opens the detail modal, a check mark means none |

### Source: where the collection came from

The Galaxy Proxy writes an installer-provenance marker when it installs each
collection, and the tab reads it back. The label tells you which channel the
collection was pulled from, which matters for support expectations:

- **Certified** — from a Red Hat certified repository (part of a supported
  Ansible Automation Platform subscription);
- **Validated** — from a Red Hat validated repository (partner content,
  tested with AAP but not certified);
- **Community** — from a community Galaxy server;
- **Git** — installed directly from a Git repository, typically via a
  `requirements.yml` entry with a `type: git` source (see
  [Git Requirements](GIT_REQUIREMENTS.md)).

An unrecognized value falls back to **Unknown**.

### Included via: Declared vs Detected vs Dependency

This is the column that answers *"why is this here?"* The engine knows two
things about every collection: whether your project *asked* for it, and
whether your content *uses* it. It classifies each installed collection as:

- **Declared** — listed in a requirements file (`requirements.yml`). You
  asked for it explicitly, with (usually) a version. This is the contract:
  what you pinned is what you get.
- **Detected** — not in any requirements file, but your playbooks and roles
  reference it by FQCN. The scan resolved those references and installed the
  collection so your content could be analyzed. Detected dependencies are
  the classic silent risk: your project depends on them at runtime, but
  nothing in the repository pins them, so a future run may resolve a
  different (or missing) version.
- **Dependency** — not declared and not directly referenced: something else
  pulled it in as a transitive dependency. You did not ask for it and may
  not use it directly, but it is in your environment.

The practical value of the distinction:

| Inclusion | You asked | You use | Risk the label surfaces |
|-----------|-----------|---------|------------------------|
| Declared | yes | maybe | Version pin drift; health of something you committed to |
| Detected | no | yes | **Unpinned runtime dependency** — consider declaring it in `requirements.yml` |
| Dependency | no | indirectly | Supply-chain exposure you did not choose |

A common outcome after reading this tab: collections that show **Detected**
are candidates for promotion to explicit declarations, so the next scan (and
every consumer of the project) resolves exactly what you meant.

### License

The license recorded by the installed collection's metadata, colored by
its classified status. Three renderings appear in the table:

- **red text** — the license status is `proprietary`. The tooltip reads
  *"This dependency is not open source. Review its license with legal
  before use."* Red is a prompt for a legal review, not a finding — no rule
  fired, but redistributing or embedding this dependency may carry
  obligations;
- plain text — the license is recorded and was **not** classified as
  proprietary. That means one of two things: it was recognized as an
  open-source license, or it could not be recognized at all (`unknown`
  status). Both render identically — only proprietary gets color — so
  plain text does not by itself confirm an open-source license. If the
  license matters for your use, read the license string and confirm;
- **Not recorded** — the collection ships no license metadata at all.

### Review findings

The count pill shows **open** findings attached to that collection —
acknowledged ones are excluded from the count. Selecting the pill opens a
modal listing every finding: severity chip, rule ID, message, category, and
file and line, with an acknowledge control. Acknowledged findings are shown
de-emphasized with an unacknowledge control. A check mark in the table
means no open findings.

![Findings detail modal](../images/screenshots/portal-dependencies-findings-modal.svg)

> **TODO (screenshot):** placeholder — replace with the real findings modal
> (the caption in the image lists what to capture).

Findings arrive from two directions:

- **collection health** — the scan ran a curated subset of APME's own rules
  *against the collection's content* installed in the session environment
  ([ADR-051](../../.sdlc/adrs/ADR-051-dependency-health-scanning.md)). Your project is clean; the collection inside it may not be.
- **dependency-category rules** — findings from your own project's rules
  that reference the collection.

Acknowledging a finding in the modal hides it from counts — the UI
counterpart of CLI suppression (see [Rule
Configuration](RULE_CONFIGURATION.md)). Acknowledgement is
permission-gated.

## The Python packages table

One row per Python package recorded in the scan environment — this includes
`ansible-core`, collection dependencies, and transitive PyPI packages, with
the same worst-first ordering and license rendering as collections.

| Column | Meaning |
|--------|---------|
| **Package** | PEP 503-normalized distribution name |
| **Version** | Installed version |
| **License** | From package metadata; red when proprietary |
| **CVEs** | Open security findings for that package; count pill opens the modal |

The **CVEs** column is fed by the dependency auditor
([ADR-051](../../.sdlc/adrs/ADR-051-dependency-health-scanning.md)): installed
packages are checked against a vulnerability database, and matching findings
are attached here. A package with a CVE count deserves attention even when
your own content is spotless — this is the supply-chain risk the tab exists
to surface.

## Dependency tree

The bottom section shows the recorded dependency tree of the scan
environment in two forms, toggled by **Diagram** / **Text tree**:

- **Diagram** — installed packages as nodes with recorded relationships as
  edges. Large graphs are truncated at 500 packages and 2,000 relationships
  for readability; a warning appears when that happens, and the text tree
  and the tables above remain complete. When no relationships were recorded,
  packages are shown without connections.
- **Text tree** — the recorded `uv pip tree` output of the session
  environment, verbatim.

![Dependency tree section](../images/screenshots/portal-dependency-tree.svg)

> **TODO (screenshot):** placeholder — replace with the real dependency tree
> (the caption in the image lists what to capture).

## Error and empty states

| State | What you see | What to do |
|-------|--------------|------------|
| No scan yet | *No quality scans yet* + **Scan** button | Run a scan to discover dependencies |
| Scan without manifest | *Run a quality scan to discover dependencies.* | Rescan |
| Gateway unreachable | *Ansible content modernization is temporarily unavailable. Check that the modernization service is running, then try again.* | Check the Gateway service, then refresh |
| No rows in a table | *No collections detected* / *No Python packages detected* | Genuine empty inventory, or a scan that installed nothing |

## Why APME records this at all

The manifest behind this tab is not just for the UI
([ADR-040](../../.sdlc/adrs/ADR-040-scan-metadata-enrichment.md)): the Gateway
persists it so that consumers — CI/CD gates, the Controller, reports — can
ask *"does this project depend on anything with critical findings?"* without
re-running a scan. The tab is the human window onto that same data.

## Further reading

- [ADR-040 — Scan Metadata Enrichment](../../.sdlc/adrs/ADR-040-scan-metadata-enrichment.md) — the dependency manifest contract
- [ADR-051 — Dependency Health Scanning](../../.sdlc/adrs/ADR-051-dependency-health-scanning.md) — collection health and CVE auditing
- [Git Requirements](GIT_REQUIREMENTS.md) — Git-sourced collections
- [Rule Configuration](RULE_CONFIGURATION.md) — suppression (the CLI counterpart of acknowledgement)
- [CLI](CLI.md) — scanning from the command line
