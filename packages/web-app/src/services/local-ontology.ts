// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 local ontology API contract.
 *
 * These helpers speak the two contract groups the local adapter binds: the six
 * native ontology operations (upload-url / ingest / status / list / overview /
 * class) and the eight local-model operations (revisions / releases /
 * deployments). Unlike the cloud helpers in `ontology-engine.ts`, every write
 * carries an explicit `clientToken`, the Smithy field names are used verbatim,
 * and the presigned PUT to the object store deliberately carries NO COA
 * credential — the browser must not send the Web access token to S3.
 *
 * All calls go through `ApiClient`, which in local mode sends the access token
 * to the same-origin `/local-api` prefix; nothing here can reach the cloud
 * ontology-engine or the induction service.
 */
import type { ApiClient } from "@components/ApiClientProvider";

/** A fresh request token. A monotonic counter guarantees uniqueness even when
 *  a platform has no crypto.randomUUID, so two uploads never share a token. */
let tokenCounter = 0;
export function newClientToken(): string {
  tokenCounter += 1;
  const random =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now().toString(36)}-${tokenCounter}`;
  return `${random}-${tokenCounter}`;
}

function qs(
  params: Record<string, string | number | boolean | undefined>,
): string {
  const pairs = Object.entries(params)
    .filter(([, value]) => value !== undefined && value !== "")
    .map(
      ([key, value]) =>
        `${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`,
    );
  return pairs.length ? `?${pairs.join("&")}` : "";
}

export interface LocalUploadIssue {
  uploadUrl: string;
  s3Key: string;
  uploadId: string;
  ontologyId: string;
  format: string;
  expiresAt: string;
}

/** POST /ontologies/upload-url — canonical Smithy body, no clientToken here
 *  (the token is bound at submit time, per the native contract). */
export async function issueLocalUpload(
  api: ApiClient,
  namespace: string,
  input: {
    filename: string;
    contentType: string;
    ontologyId: string;
    title: string;
  },
): Promise<LocalUploadIssue> {
  return api.post<LocalUploadIssue>(
    `/namespaces/${encodeURIComponent(namespace)}/ontologies/upload-url`,
    {
      filename: input.filename,
      contentType: input.contentType,
      ontologyId: input.ontologyId,
      title: input.title,
    },
  );
}

/**
 * Conditional PUT to the presigned object-store URL. The signature already
 * binds `If-None-Match: *`, so a repeat PUT cannot overwrite the staged bytes.
 * No Authorization header is added: the browser must never forward the COA
 * access token to the object store. Returns only after a successful PUT; the
 * caller submits the ingest exactly once, and never on a PUT failure.
 */
export async function putLocalObject(
  uploadUrl: string,
  file: File,
  contentType: string,
): Promise<void> {
  let response: Response;
  try {
    response = await fetch(uploadUrl, {
      method: "PUT",
      headers: {
        "Content-Type": contentType,
        "If-None-Match": "*",
      },
      body: file,
    });
  } catch (error) {
    throw new Error(
      `Upload failed before the object store responded: ${error instanceof Error ? error.message : "network error"}`,
      { cause: error },
    );
  }
  if (!response.ok) {
    throw new Error(
      `Upload was rejected (${response.status} ${response.statusText}). Request a fresh upload URL and try again.`,
    );
  }
}

export interface LocalIngestJob {
  jobId: string;
  ontologyId: string;
  status: "pending" | "running" | "completed" | "failed" | "embeddings_sync";
  error?: string | null;
  result?: { ontologyId?: string; classCount?: number } | null;
}

const TERMINAL_STATUSES = new Set(["completed", "failed"]);
export function isTerminal(job: LocalIngestJob): boolean {
  return TERMINAL_STATUSES.has(job.status);
}

/** POST /ontologies/{ontologyId}/ingest-from-s3 — 202 with a trackable job. */
export async function submitLocalIngest(
  api: ApiClient,
  namespace: string,
  ontologyId: string,
  input: {
    s3Key: string;
    format: string;
    title: string;
    clientToken: string;
  },
): Promise<LocalIngestJob> {
  const body = await api.post<{ result: LocalIngestJob }>(
    `/namespaces/${encodeURIComponent(namespace)}/ontologies/${encodeURIComponent(ontologyId)}/ingest-from-s3`,
    {
      s3Key: input.s3Key,
      format: input.format,
      title: input.title,
      ontologyType: "user_uploaded",
      clientToken: input.clientToken,
    },
  );
  return body.result;
}

/** GET /ontologies/{ontologyId}/ingest-status/{jobId} — re-authorized per call.
 *  A 404 (unknown/foreign job) and 503 (store unreadable) are surfaced as
 *  ApiError; the UI must not turn either into a failed job. */
export async function getLocalIngestStatus(
  api: ApiClient,
  namespace: string,
  ontologyId: string,
  jobId: string,
): Promise<LocalIngestJob> {
  const body = await api.get<{ result: LocalIngestJob }>(
    `/namespaces/${encodeURIComponent(namespace)}/ontologies/${encodeURIComponent(ontologyId)}/ingest-status/${encodeURIComponent(jobId)}`,
  );
  return body.result;
}

export interface LocalOntologyRecord {
  ontologyId: string;
  uri?: string;
  title?: string;
  ontologyType?: string;
  parseStatus?: string;
  classCount?: number;
  propertyCount?: number;
  registrationId?: string;
  createdAt?: string;
}

export async function listLocalOntologies(
  api: ApiClient,
  namespace: string,
  opts?: { limit?: number; nextToken?: string },
): Promise<{ ontologies: LocalOntologyRecord[]; nextToken?: string }> {
  return api.get(
    `/namespaces/${encodeURIComponent(namespace)}/ontologies${qs({
      maxResults: opts?.limit,
      nextToken: opts?.nextToken,
    })}`,
  );
}

export interface LocalOverview {
  ontologyId: string;
  graphUri: string;
  classes: { uri: string; label?: string }[];
  objectProperties: {
    uri: string;
    label?: string;
    domain?: string;
    range?: string;
  }[];
  datatypeProperties: {
    uri: string;
    label?: string;
    domain?: string;
    range?: string;
  }[];
  totalClasses: number;
  totalObjectProperties: number;
  totalDatatypeProperties: number;
}

export async function getLocalOverview(
  api: ApiClient,
  namespace: string,
  ontologyId: string,
  opts?: { limit?: number; offset?: number; sample?: boolean },
): Promise<LocalOverview> {
  return api.get(
    `/namespaces/${encodeURIComponent(namespace)}/graph/ontology-overview${qs({
      ontologyId,
      ...opts,
    })}`,
  );
}

export interface LocalClassVertex {
  uri: string;
  kind: string;
  labels: string[];
  edges: { predicate: string; target: string; kind: string }[];
  isMapped: boolean;
  graphUris: string[];
}

export async function getLocalClass(
  api: ApiClient,
  namespace: string,
  uri: string,
  registrationId?: string,
): Promise<LocalClassVertex> {
  return api.get(
    `/namespaces/${encodeURIComponent(namespace)}/graph/class${qs({
      uri,
      registrationId,
    })}`,
  );
}

// ── local-model operations ────────────────────────────────────────────

function localModelPath(namespace: string, suffix: string): string {
  return `/namespaces/${encodeURIComponent(namespace)}/local-model${suffix}`;
}

export interface LocalRevision {
  revisionId: string;
  ontologyId: string;
  digest?: string;
  createdAt?: string;
  source?: { registrationId?: string; ontologyId?: string };
}

export async function listLocalRevisions(
  api: ApiClient,
  namespace: string,
  opts?: { ontologyId?: string; limit?: number; nextToken?: string },
): Promise<{ items: LocalRevision[]; nextToken?: string }> {
  return api.get(
    localModelPath(
      namespace,
      `/revisions${qs({
        ontologyId: opts?.ontologyId,
        maxResults: opts?.limit,
        nextToken: opts?.nextToken,
      })}`,
    ),
  );
}

/** Create a revision from a registration (Mode A) or an explicit new revision
 *  (Mode B: baseRevisionId + s3Key together). Never adds unselected items. */
export async function createLocalRevision(
  api: ApiClient,
  namespace: string,
  input: {
    registrationId: string;
    clientToken: string;
    baseRevisionId?: string;
    s3Key?: string;
  },
): Promise<{ revisionId: string; registrationId?: string }> {
  const body: Record<string, string> = {
    registrationId: input.registrationId,
    clientToken: input.clientToken,
  };
  if (input.baseRevisionId !== undefined && input.s3Key !== undefined) {
    body.baseRevisionId = input.baseRevisionId;
    body.s3Key = input.s3Key;
  }
  return api.post(localModelPath(namespace, "/revisions"), body);
}

export interface LocalRelease {
  releaseId: string;
  manifestSha256?: string;
  updateSeq?: number;
  status?: string;
  graphs?: { ontologyId: string; revision: string; graphIri: string }[];
}

export async function listLocalReleases(
  api: ApiClient,
  namespace: string,
  opts?: { limit?: number; nextToken?: string },
): Promise<{
  items: LocalRelease[];
  nextToken?: string;
  activeReleaseId?: string | null;
  updateSeq?: number;
}> {
  return api.get(
    localModelPath(
      namespace,
      `/releases${qs({ maxResults: opts?.limit, nextToken: opts?.nextToken })}`,
    ),
  );
}

/** Publish the FULL selected revision set — the UI passes exactly what the
 *  user confirmed, never auto-including artifacts. */
export async function createLocalRelease(
  api: ApiClient,
  namespace: string,
  input: { revisionIds: string[]; clientToken: string },
): Promise<LocalRelease> {
  return api.post(localModelPath(namespace, "/releases"), {
    revisionIds: input.revisionIds,
    clientToken: input.clientToken,
  });
}

export async function createLocalDeployment(
  api: ApiClient,
  namespace: string,
  input: { releaseId: string; expectedSeq: number; clientToken: string },
): Promise<{ deploymentId: string; releaseId: string; status: string }> {
  return api.post(localModelPath(namespace, "/deployments"), {
    releaseId: input.releaseId,
    expectedSeq: input.expectedSeq,
    clientToken: input.clientToken,
  });
}

export interface LocalDeployment {
  deploymentId: string;
  releaseId: string;
  status: "pending" | "running" | "completed" | "failed";
  error?: string | null;
  activeReleaseId?: string;
  updateSeq?: number;
}

export async function getLocalDeployment(
  api: ApiClient,
  namespace: string,
  deploymentId: string,
): Promise<LocalDeployment> {
  return api.get(
    localModelPath(
      namespace,
      `/deployments/${encodeURIComponent(deploymentId)}`,
    ),
  );
}
