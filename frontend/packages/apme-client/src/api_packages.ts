// Ansible collection and Python package inventory.
import type {
  CollectionDetail,
  CollectionProjectRef,
  CollectionSummary,
  PythonPackageDetail,
  PythonPackageSummary,
} from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import { request } from "./api_core.js";

/** List Ansible collections known to the Gateway. */
export function listCollections(
  limit = 200,
  offset = 0,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<CollectionSummary[]> {
  return request(
    `/collections?limit=${limit}&offset=${offset}`,
    undefined,
    adapter,
  );
}

/** Fetch metadata and project usage for one collection. */
export function getCollectionDetail(
  fqcn: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<CollectionDetail> {
  return request(
    `/collections/${encodeURIComponent(fqcn)}`,
    undefined,
    adapter,
  );
}

/** List projects that use a collection. */
export function listCollectionProjects(
  fqcn: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<CollectionProjectRef[]> {
  return request(
    `/collections/${encodeURIComponent(fqcn)}/projects`,
    undefined,
    adapter,
  );
}

/** List Python packages known to the Gateway. */
export function listPythonPackages(
  limit = 200,
  offset = 0,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<PythonPackageSummary[]> {
  return request(
    `/python-packages?limit=${limit}&offset=${offset}`,
    undefined,
    adapter,
  );
}

/** Fetch metadata and project usage for one Python package. */
export function getPythonPackageDetail(
  name: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<PythonPackageDetail> {
  return request(
    `/python-packages/${encodeURIComponent(name)}`,
    undefined,
    adapter,
  );
}
