/* Copyright Red Hat. Licensed under the Apache License, Version 2.0. */
import { execFileSync, spawnSync } from "node:child_process";
import {
    mkdirSync,
    mkdtempSync,
    readFileSync,
    rmSync,
    writeFileSync,
} from "node:fs";
import { dirname, join, resolve } from "node:path";
import { tmpdir } from "node:os";
import { parseArgs } from "node:util";
import {
    releaseArtifactFiles,
    verifyArtifactChecksums,
} from "../../backstage/scripts/release-artifacts.mjs";

const { values } = parseArgs({
    options: {
        version: { type: "string" },
        "portal-checkout": { type: "string" },
        artifacts: { type: "string" },
        "release-dir": { type: "string" },
        output: { type: "string", default: "dist/portal-adoption.patch" },
    },
});
if (!values.version || !/^\d+\.\d+\.\d+(?:-[\da-z.-]+)?$/i.test(values.version))
    throw new Error("Supply --version for the APME release to adopt");
if (Boolean(values.artifacts) === Boolean(values["release-dir"])) {
    throw new Error(
        "Supply --release-dir for published tarballs or --artifacts for local rehearsal",
    );
}
const packageFiles = releaseArtifactFiles(values.version, true);
if (values["release-dir"]) {
    verifyArtifactChecksums(
        resolve(values["release-dir"]),
        packageFiles.values(),
    );
}
const portal = resolve(
    values["portal-checkout"] ??
        process.env.APME_PORTAL_CHECKOUT ??
        "../ansible-backstage-plugins",
);
const output = resolve(values.output);
const repositoryOverviewPatch = readFileSync(
    new URL("../patches/repository-overview.patch", import.meta.url),
    "utf8",
);
const checkOverviewPatch = (...options) => {
    const result = spawnSync(
        "git",
        ["-C", portal, "apply", "--check", ...options],
        { input: repositoryOverviewPatch, encoding: "utf8" },
    );
    if (result.error) throw result.error;
    return result;
};
const overviewCheck = checkOverviewPatch();
const includeOverviewPatch = overviewCheck.status === 0;
if (!includeOverviewPatch && checkOverviewPatch("--reverse").status !== 0) {
    throw new Error(
        `Cannot apply the repository overview changes to ${portal}: ${overviewCheck.stderr.trim()}`,
    );
}
const packageUrl = (name) => {
    const file = packageFiles.get(name);
    return values.artifacts
        ? `file:${join(resolve(values.artifacts), file)}`
        : `https://github.com/ansible/apme/releases/download/v${values.version}/${file}`;
};
const changes = new Map();
const read = (file) => readFileSync(join(portal, file), "utf8");
const requireMatch = (file, matched, description) => {
    if (!matched) throw new Error(`Expected ${description} in ${file}`);
};
const replaceRequired = (file, content, pattern, replacement) => {
    const updated = content.replaceAll(pattern, replacement);
    requireMatch(file, updated !== content, String(pattern));
    return updated;
};
const updateJson = (file, update) => {
    const manifest = JSON.parse(read(file));
    update(manifest);
    changes.set(file, JSON.stringify(manifest, null, 2) + "\n");
};
const oldFrontend = "@ansible/plugin-backstage-apme";
const newFrontend = "@apme/portal-plugin";
const backendEntry = "workspaces/portal-core/packages/backend/src/index.ts";
const backendReplacements = {
    "@ansible/backstage-plugin-catalog-backend-module-apme":
        "@apme/portal-plugin-backend/catalog",
    "@ansible/scaffolder-backend-module-apme":
        "@apme/portal-plugin-backend/scaffolder",
};
for (const file of [
    "workspaces/portal-core/packages/app/src/composition.ts",
    "workspaces/portal-core/packages/app/src/composition.test.tsx",
    "workspaces/portal-core/packages/app/src/sourceDiscovery.test.tsx",
    backendEntry,
    "scripts/portal-development.cjs",
    "scripts/portal-development.test.cjs",
]) {
    let content = read(file);
    const replacements =
        file === backendEntry
            ? backendReplacements
            : { [oldFrontend]: newFrontend };
    for (const [before, after] of Object.entries(replacements))
        content = replaceRequired(file, content, before, after);
    if (file === "scripts/portal-development.cjs") {
        // Bundled dependencies may be released artifacts outside the workspace.
        // Reject them before asking the workspace-only resolver to look them up.
        const resolution =
            "  const plugins = selectedWorkspacePlugins(root, names, { frontendOnly: true });\n";
        const nameCheck = "    if (!manifest.dependencies?.[name])";
        content = replaceRequired(file, content, resolution, "");
        content = replaceRequired(
            file,
            content,
            nameCheck,
            `  }\n${resolution}  for (const name of names) {\n${nameCheck}`,
        );
    }
    if (file === "scripts/portal-development.test.cjs") {
        content = replaceRequired(
            file,
            content,
            "    f.plugin(name);\n    f.app({ [name]: 'workspace:^' });",
            "    if (name !== '@apme/portal-plugin') f.plugin(name);\n    f.app({\n      [name]: name === '@apme/portal-plugin' ? '1.0.0' : 'workspace:^',\n    });",
        );
    }
    changes.set(file, content);
}
// The test exercised the former catalog API factory. The native host
// composition tests continue to exercise plugin discovery.
const compatibilityTest =
    "workspaces/portal-core/packages/app/src/catalogCompatibility.test.ts";
const compatibilitySource = read(compatibilityTest);
requireMatch(
    compatibilityTest,
    compatibilitySource.includes("resolves APME legacy contributions") &&
        !/from ['"]@ansible\/plugin-backstage-apme\/alpha['"]/.test(
            compatibilitySource,
        ),
    "the retired catalog compatibility test",
);
changes.set(compatibilityTest, null);
for (const kind of ["app", "backend"]) {
    const file = `workspaces/portal-core/packages/${kind}/package.json`;
    updateJson(file, ({ dependencies }) => {
        if (kind === "app") {
            requireMatch(
                file,
                Object.hasOwn(dependencies, "@ansible/plugin-backstage-apme"),
                "the Portal APME frontend dependency",
            );
            delete dependencies["@ansible/plugin-backstage-apme"];
            dependencies["@apme/portal-plugin"] = packageUrl(
                "@apme/portal-plugin",
            );
            dependencies["@ansible/portal-extension-common"] = "workspace:^";
            dependencies["@backstage/backend-plugin-api"] = "1.10.0";
        } else {
            for (const name of [
                "@ansible/backstage-plugin-catalog-backend-module-apme",
                "@ansible/scaffolder-backend-module-apme",
            ]) {
                requireMatch(file, Object.hasOwn(dependencies, name), name);
                delete dependencies[name];
            }
            dependencies["@apme/portal-plugin-backend"] = packageUrl(
                "@apme/portal-plugin-backend",
            );
        }
    });
}
updateJson("package.json", (manifest) => {
    requireMatch(
        "package.json",
        manifest.workspaces.packages.includes("workspaces/apme/plugins/*"),
        "the APME workspace glob",
    );
    manifest.workspaces.packages = manifest.workspaces.packages.filter(
        (pattern) => pattern !== "workspaces/apme/plugins/*",
    );
});
const tsconfig = "tsconfig.json";
const updatedTsconfig = replaceRequired(
    tsconfig,
    read(tsconfig),
    /^    "workspaces\/apme\/.*",\n/gm,
    "",
);
requireMatch(
    tsconfig,
    !updatedTsconfig.includes("workspaces/apme/"),
    "all APME workspace globs to be removed",
);
changes.set(tsconfig, updatedTsconfig);
for (const file of [
    ".github/workflows/code-quality.yml",
    ".github/workflows/push.yml",
    "sonar-project.properties",
]) {
    let content = replaceRequired(
        file,
        read(file),
        "workspaces/apme/plugins,",
        "",
    );
    if (
        file === ".github/workflows/code-quality.yml" &&
        content.includes("Resolve trusted Sonar source layout")
    ) {
        for (const operator of ["&&", "||"]) {
            content = replaceRequired(
                file,
                content,
                `             [ -d workspaces/apme/plugins ] ${operator}\n`,
                "",
            );
        }
    }
    requireMatch(
        file,
        !content.includes("workspaces/apme"),
        "all APME path references to be removed",
    );
    changes.set(file, content);
}
const owners = ".github/CODEOWNERS";
changes.set(
    owners,
    replaceRequired(owners, read(owners), /^\/workspaces\/apme\/ .*\n/gm, ""),
);
// APME is composed statically into Portal. Do not point RHDH at nonexistent
// dynamic exports or reintroduce the removed legacy registration side effects.
const overlay =
    "workspaces/portal-core/dynamic-plugins.portal-extension.dev.yaml";
const overlayPackages = Array.from(
    read(overlay).matchAll(/^  - package: (.+)$/gm),
    ([, name]) => name,
);
requireMatch(
    overlay,
    overlayPackages.length === 3 &&
        [
            "./local-plugins/portal-dev/portal-core",
            "./local-plugins/portal-dev/backstage-apme",
            "./local-plugins/portal-dev/catalog-backend-module-apme",
        ].every((name) => overlayPackages.includes(name)),
    "the Portal SDK and retired APME dynamic entries",
);
changes.set(
    overlay,
    `# Portal SDK singleton provider for the development overlay.\n# APME-owned tarballs are installed and composed statically through\n# composition.ts and backend.add; they have no separate dynamic overlay entries.\nplugins:\n  - package: ./local-plugins/portal-dev/portal-core\n    disabled: false\n    sharedPackages:\n      - '@ansible/portal-extension-api'\n      - '@ansible/portal-extension-host'\n`,
);
const staging = mkdtempSync(join(tmpdir(), "apme-portal-adoption-"));
try {
    let patch = includeOverviewPatch ? repositoryOverviewPatch : "";
    for (const [file, content] of changes) {
        const before = join(staging, "before", file);
        const after = join(staging, "after", file);
        mkdirSync(dirname(before), { recursive: true });
        mkdirSync(dirname(after), { recursive: true });
        writeFileSync(before, read(file));
        if (content !== null) writeFileSync(after, content);
        let diff;
        try {
            diff = execFileSync(
                "git",
                [
                    "diff",
                    "--no-index",
                    "--",
                    before,
                    content === null ? "/dev/null" : after,
                ],
                { encoding: "utf8" },
            );
        } catch (error) {
            if (error.status !== 1) throw error;
            diff = error.stdout;
        }
        patch += diff
            .replaceAll(join(staging, "before") + "/", "/")
            .replaceAll(join(staging, "after") + "/", "/");
    }
    mkdirSync(dirname(output), { recursive: true });
    writeFileSync(output, patch);
    console.log(
        `Prepared ${output}. Apply in an isolated Portal worktree for rehearsal, remove workspaces/apme there, and regenerate Yarn's lockfile.`,
    );
} finally {
    rmSync(staging, { recursive: true, force: true });
}
