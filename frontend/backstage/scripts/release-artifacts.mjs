import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const standalonePackages = [
    "@apme/client",
    "@apme/ui-workflow",
    "@apme/backstage-plugin",
    "@apme/backstage-plugin-backend",
];
const portalPackages = ["@apme/portal-plugin", "@apme/portal-plugin-backend"];

export function releaseArtifactFiles(version, withPortal) {
    const names = withPortal
        ? [...standalonePackages, ...portalPackages]
        : standalonePackages;
    return new Map(
        names.map((name) => [
            name,
            `${name.slice(1).replace("/", "-")}-${version}.tgz`,
        ]),
    );
}

export function verifyArtifactChecksums(directory, expectedFiles) {
    const manifest = readFileSync(join(directory, "SHA256SUMS"), "utf8");
    const checksums = new Map();
    for (const line of manifest.trimEnd().split(/\r?\n/)) {
        const entry = /^([a-f0-9]{64}) [ *]([^\s]+)$/i.exec(line);
        if (!entry || checksums.has(entry[2])) {
            throw new Error(
                "SHA256SUMS contains an invalid or duplicate entry",
            );
        }
        checksums.set(entry[2], entry[1].toLowerCase());
    }
    for (const file of expectedFiles) {
        const expected = checksums.get(file);
        if (!expected) throw new Error(`SHA256SUMS is missing ${file}`);
        const bytes = readFileSync(join(directory, file));
        const actual = createHash("sha256").update(bytes).digest("hex");
        if (actual !== expected)
            throw new Error(`Checksum mismatch for ${file}`);
    }
}
