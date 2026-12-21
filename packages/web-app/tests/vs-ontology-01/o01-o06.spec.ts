// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 browser acceptance O01-O06 (task 5.5 scripts).
 *
 * These are the live-environment scripts: they drive the real local console,
 * Keycloak realm, ExtendDB, SeaweedFS and vs-onto01 Fuseki slots. They are
 * COLLECTED unconditionally (so `--list` verifies the six cases) but SKIP at
 * runtime unless the corresponding credentials are supplied — no secret is
 * stored in the repo. The full run and evidence capture are task 6.1-6.6.
 *
 *   pnpm --filter coa-web-app exec playwright test -c tests/vs-ontology-01 --list
 *   COA_ONTO01_OWNER_PASSWORD=... pnpm --filter coa-web-app exec playwright test -c tests/vs-ontology-01
 */
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { expect, test, type Page } from "@playwright/test";
import {
  installNetworkAudit,
  issueLocalUpload,
  liveEnabled,
  localApi,
  loginThroughKeycloak,
  mcpDescribeSchema,
  ownerPassword,
  putLocalUpload,
  readerPassword,
  signOut,
  stubOntologyRuntimeConfig,
  submitLocalIngest,
} from "./helpers";

const OWNER = process.env.COA_ONTO01_OWNER ?? "owner@example.com";
const READER = process.env.COA_ONTO01_READER ?? "viewer@example.com";
const SALES_NS = process.env.COA_ONTO01_SALES_NS ?? "";
const LOGISTICS_NS = process.env.COA_ONTO01_LOGISTICS_NS ?? "";
const REPO_ROOT = fileURLToPath(new URL("../../../../", import.meta.url));
const GRANT_SCRIPT = `${REPO_ROOT}scripts/vs-ontology-01/browser_grants.py`;
const SLOT_RECLAIM_SCRIPT = `${REPO_ROOT}scripts/vs-ontology-01/slot_reclaim.py`;
const EVIDENCE_DIR =
  process.env.COA_ONTO01_EVIDENCE_DIR ??
  "/Users/liji/workspace/.vs-onto01-evidence/browser-acceptance-20261221";

type FixtureAction = "withdraw" | "restore" | "archive" | "unarchive";

function runGrantFixture(action: FixtureAction, namespace: string, backup: string): void {
  const grantAction = action === "withdraw" || action === "restore";
  execFileSync(
    process.env.UV_BIN ?? "uv",
    [
      "run",
      "--project",
      REPO_ROOT,
      "python",
      GRANT_SCRIPT,
      action,
      "--namespace",
      namespace,
      ...(grantAction ? ["--email", OWNER] : []),
      "--backup",
      backup,
    ],
    { stdio: "pipe" },
  );
}

// Deployments allocate only ``free`` slots; every successful switch leaves the
// previous slot ``retained`` for in-flight readers. The local acceptance has no
// external readers, so the documented operator action (reclaim non-serving
// slots) runs before each deployment wave.
function runSlotReclaim(): void {
  execFileSync(
    process.env.UV_BIN ?? "uv",
    ["run", "--offline", "--project", REPO_ROOT, "python", SLOT_RECLAIM_SCRIPT],
    { stdio: "pipe" },
  );
}

// The authorization and namespace-state tables live on one ExtendDB container
// (:18080). Stopping it is the real read-failure injection for O06: the gate
// must fail closed and every later call must be refused until it returns.
const AUTH_DB_CONTAINER = "vs-console01-extenddb";

function stopAuthExtendDb(): void {
  execFileSync("docker", ["stop", "-t", "3", AUTH_DB_CONTAINER], { stdio: "pipe" });
}

function startAuthExtendDb(): void {
  execFileSync("docker", ["start", AUTH_DB_CONTAINER], { stdio: "pipe" });
}

async function waitUntilRecovered(page: Page, namespace: string): Promise<void> {
  const path = `/namespaces/${encodeURIComponent(namespace)}/ontologies?maxResults=1`;
  for (let attempt = 0; attempt < 45; attempt += 1) {
    const response = await localApi(page, "GET", path);
    if (response.status === 200) return;
    await page.waitForTimeout(1000);
  }
  throw new Error("The authorization dependency did not recover in time");
}

const CUSTOMER_TTL = [
  "@prefix owl: <http://www.w3.org/2002/07/owl#> .",
  "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
  "@prefix ex: <http://example.com/> .",
  "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
  "ex:Customer a owl:Class ; rdfs:label 'Customer' .",
  "ex:Order a owl:Class ; rdfs:label 'Order' .",
  "ex:orderNumber a owl:DatatypeProperty ; rdfs:domain ex:Order ; rdfs:range xsd:string .",
  "ex:placedBy a owl:ObjectProperty ; rdfs:domain ex:Order ; rdfs:range ex:Customer .",
].join("\n");

const DIFFERENT_TTL = CUSTOMER_TTL.replace(
  "ex:placedBy a owl:ObjectProperty ; rdfs:domain ex:Order ; rdfs:range ex:Customer .",
  "ex:trackingCode a owl:DatatypeProperty ; rdfs:domain ex:Order ; rdfs:range xsd:string .",
);

const RESERVED_ID = "urn:coa:vocab#GovernedMetrics";
const VOCAB_URI = "http://coa.amazon.com/vocab/coa#";

const GOVERNED_TTL = [
  "@prefix owl: <http://www.w3.org/2002/07/owl#> .",
  "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
  "@prefix ex: <http://example.com/> .",
  `@prefix coa: <${VOCAB_URI}> .`,
  "ex:Customer a owl:Class ; rdfs:label 'Customer' ; coa:isMapped true .",
].join("\n");

const RDFS_CLASS_TTL = [
  "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
  "@prefix ex: <http://example.com/> .",
  "ex:ReferenceOnly a rdfs:Class ; rdfs:label 'Reference only' .",
].join("\n");

const ORDER_DATE_TTL = [
  "@prefix owl: <http://www.w3.org/2002/07/owl#> .",
  "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
  "@prefix ex: <http://example.com/> .",
  "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
  "ex:Customer a owl:Class ; rdfs:label 'Customer' .",
  "ex:Order a owl:Class ; rdfs:label 'Order' .",
  "ex:orderNumber a owl:DatatypeProperty ; rdfs:domain ex:Order ; rdfs:range xsd:string .",
  "ex:orderDate a owl:DatatypeProperty ; rdfs:domain ex:Order ; rdfs:range xsd:date .",
  "ex:placedBy a owl:ObjectProperty ; rdfs:domain ex:Order ; rdfs:range ex:Customer .",
].join("\n");

const CROSS_CLASS_TTL = [
  "@prefix owl: <http://www.w3.org/2002/07/owl#> .",
  "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
  "@prefix ex: <http://example.com/> .",
  "ex:CrossCustomer a owl:Class ; rdfs:label 'Cross customer' .",
].join("\n");

const CROSS_PROPERTY_TTL = [
  "@prefix owl: <http://www.w3.org/2002/07/owl#> .",
  "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
  "@prefix ex: <http://example.com/> .",
  "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
  "ex:linkedCustomer a owl:ObjectProperty ; rdfs:domain ex:Order ; rdfs:range ex:CrossCustomer .",
  "ex:crossCode a owl:DatatypeProperty ; rdfs:domain ex:CrossCustomer ; rdfs:range xsd:string .",
].join("\n");

interface LocalRevisionRecord {
  revisionId: string;
  ontologyId: string;
  digest?: string;
  source?: { registrationId?: string; ontologyId?: string };
}

interface LocalReleaseReceipt {
  releaseId: string;
  manifestSha256?: string;
  activeReleaseId?: string | null;
  updateSeq?: number;
  graphs?: { ontologyId: string; revision: string }[];
}

interface LocalDeploymentReceipt {
  deploymentId: string;
  releaseId: string;
  status: string;
  error?: string;
}

async function waitForReleaseState(
  page: Page,
  namespace: string,
  releaseId: string,
  updateSeq: number,
): Promise<void> {
  const path = `/namespaces/${encodeURIComponent(namespace)}/local-model/releases`;
  for (let attempt = 0; attempt < 30; attempt += 1) {
    const response = await localApi<{
      activeReleaseId?: string | null;
      updateSeq?: number;
    }>(page, "GET", path);
    if (
      response.status === 200 &&
      response.body.activeReleaseId === releaseId &&
      response.body.updateSeq === updateSeq
    ) {
      return;
    }
    await page.waitForTimeout(1000);
  }
  throw new Error(`Release ${releaseId} did not become active at seq ${updateSeq}`);
}

async function waitForDeployment(
  page: Page,
  namespace: string,
  deploymentId: string,
): Promise<Record<string, unknown>> {
  const path = `/namespaces/${encodeURIComponent(namespace)}/local-model/deployments/${encodeURIComponent(deploymentId)}`;
  for (let attempt = 0; attempt < 40; attempt += 1) {
    const response = await localApi<Record<string, unknown>>(page, "GET", path);
    if (
      response.status === 200 &&
      (response.body.status === "completed" || response.body.status === "failed")
    ) {
      return response.body;
    }
    await page.waitForTimeout(1000);
  }
  throw new Error(`Deployment ${deploymentId} did not reach a terminal state`);
}

async function createRevision<T extends Record<string, unknown>>(
  page: Page,
  namespace: string,
  body: T,
): Promise<LocalApiResponse<LocalRevisionRecord>> {
  return localApi<LocalRevisionRecord>(
    page,
    "POST",
    `/namespaces/${encodeURIComponent(namespace)}/local-model/revisions`,
    body,
  );
}

async function createRelease(
  page: Page,
  namespace: string,
  revisionIds: string[],
  clientToken: string,
): Promise<LocalApiResponse<LocalReleaseReceipt>> {
  return localApi<LocalReleaseReceipt>(
    page,
    "POST",
    `/namespaces/${encodeURIComponent(namespace)}/local-model/releases`,
    { revisionIds, clientToken },
  );
}

async function createDeployment(
  page: Page,
  namespace: string,
  releaseId: string,
  expectedSeq: number,
  clientToken: string,
): Promise<LocalApiResponse<LocalDeploymentReceipt>> {
  return localApi<LocalDeploymentReceipt>(
    page,
    "POST",
    `/namespaces/${encodeURIComponent(namespace)}/local-model/deployments`,
    { releaseId, expectedSeq, clientToken },
  );
}

async function stageTurtle(
  page: Page,
  namespace: string,
  ontologyId: string,
  title: string,
  turtle: string,
  clientToken: string,
): Promise<string> {
  const issued = await issueLocalUpload(page, namespace, {
    filename: `${ontologyId.replace(/[^A-Za-z0-9._-]/g, "_")}.ttl`,
    contentType: "text/turtle",
    ontologyId,
    title,
  });
  expect(issued.status).toBe(200);
  expect(await putLocalUpload(page, issued.body.uploadUrl, turtle)).toBe(200);
  expect(clientToken).toBeTruthy();
  return issued.body.s3Key;
}

async function openLocalOntology(page: Page, namespaceId: string): Promise<void> {
  stubOntologyRuntimeConfig(page, true);
  await page.goto(`/namespaces/${namespaceId}`);
  await expect(page.getByText("Catalog")).toBeVisible();
}

async function waitForIngestStatus(
  page: Page,
  namespace: string,
  ontologyId: string,
  jobId: string,
  expected: "completed" | "failed",
): Promise<Record<string, unknown>> {
  const path = `/namespaces/${encodeURIComponent(namespace)}/ontologies/${encodeURIComponent(ontologyId)}/ingest-status/${encodeURIComponent(jobId)}`;
  for (let attempt = 0; attempt < 30; attempt += 1) {
    const response = await localApi<{ result?: Record<string, unknown> }>(page, "GET", path);
    if (response.status === 200 && response.body.result?.status === expected) {
      return response.body.result;
    }
    await page.waitForTimeout(1000);
  }
  throw new Error(`Ingest job ${jobId} did not reach ${expected}`);
}

async function uploadTurtle(
  page: Page,
  ontologyId: string,
  title: string,
  turtle: string,
  previousJobId?: string,
): Promise<string> {
  await page.getByRole("tab", { name: "Upload ontology" }).click();
  await page.getByLabel("Ontology ID").fill(ontologyId);
  await page.getByLabel("Title").fill(title);
  const input = page.locator('input[type="file"]');
  await input.setInputFiles({
    name: `${ontologyId.replace(/[^A-Za-z0-9._-]/g, "_")}.ttl`,
    mimeType: "text/turtle",
    buffer: Buffer.from(turtle),
  });
  await page.getByRole("button", { name: "Upload and import" }).click();
  await expect(page.getByTestId("import-job")).toBeVisible();
  if (previousJobId) {
    await expect(page.getByTestId("import-job")).not.toContainText(previousJobId, {
      timeout: 10_000,
    });
  }
  const jobId = /Job ([0-9a-f]+):/.exec(await page.getByTestId("import-job").innerText())?.[1];
  expect(jobId).toBeTruthy();
  return jobId!;
}

async function listAllOntologyIds(page: Page, namespace: string): Promise<string[]> {
  const ids: string[] = [];
  let nextToken = "";
  let pages = 0;
  do {
    const query = `?maxResults=1${nextToken ? `&nextToken=${encodeURIComponent(nextToken)}` : ""}`;
    const response = await localApi<{
      ontologies: { ontologyId: string }[];
      nextToken?: string;
    }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(namespace)}/ontologies${query}`,
    );
    expect(response.status).toBe(200);
    ids.push(...response.body.ontologies.map((item) => item.ontologyId));
    nextToken = response.body.nextToken ?? "";
    pages += 1;
  } while (nextToken && pages < 200);
  expect(pages, "paging must follow at least one continuation token").toBeGreaterThan(1);
  expect(new Set(ids).size, "paged catalog must not repeat rows").toBe(ids.length);
  return ids;
}

async function registrationIdFor(
  page: Page,
  namespace: string,
  ontologyId: string,
): Promise<string> {
  const catalog = await localApi<{
    ontologies: { ontologyId: string; registrationId?: string }[];
  }>(
    page,
    "GET",
    `/namespaces/${encodeURIComponent(namespace)}/ontologies`,
  );
  const registrationId = catalog.body.ontologies.find(
    (item) => item.ontologyId === ontologyId,
  )?.registrationId;
  expect(registrationId).toBeTruthy();
  return registrationId!;
}

interface ApiUploadResult {
  uploadUrl: string;
  s3Key: string;
  clientToken: string;
  jobId: string;
  request: { s3Key: string; format: string; title: string; clientToken: string };
}

async function uploadThroughApi(
  page: Page,
  namespace: string,
  ontologyId: string,
  title: string,
  turtle: string,
  clientToken: string,
): Promise<ApiUploadResult> {
  const issued = await issueLocalUpload(page, namespace, {
    filename: `${ontologyId.replace(/[^A-Za-z0-9._-]/g, "_")}.ttl`,
    contentType: "text/turtle",
    ontologyId,
    title,
  });
  expect(issued.status).toBe(200);
  expect(issued.body.uploadUrl).toBeTruthy();
  expect(await putLocalUpload(page, issued.body.uploadUrl, turtle)).toBe(200);

  const request = {
    s3Key: issued.body.s3Key,
    format: "turtle",
    title,
    clientToken,
  };
  const submitted = await submitLocalIngest(page, namespace, ontologyId, request);
  expect(submitted.status).toBe(202);
  expect(submitted.body.result.jobId).toBeTruthy();
  return {
    uploadUrl: issued.body.uploadUrl,
    s3Key: issued.body.s3Key,
    clientToken,
    jobId: submitted.body.result.jobId,
    request,
  };
}

test.describe("VS-ONTOLOGY-01 O01-O06", () => {
  test.skip(!liveEnabled, "set COA_ONTO01_OWNER_PASSWORD (and namespace ids) to run live");

  test("O01 create sales, upload, track job, browse after reload", async ({ page }) => {
    const audit = installNetworkAudit(page);
    const runId = Date.now().toString(36);
    const ontologyId = `urn:sales:order:${runId}`;
    await loginThroughKeycloak(page, OWNER, ownerPassword);
    await openLocalOntology(page, SALES_NS);

    const beforeRevisions = await localApi<{ items: unknown[] }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/local-model/revisions?ontologyId=${encodeURIComponent(ontologyId)}`,
    );
    const beforeReleases = await localApi<{ items: unknown[] }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/local-model/releases`,
    );
    expect(beforeRevisions.status).toBe(200);
    expect(beforeReleases.status).toBe(200);

    const jobId = await uploadTurtle(page, ontologyId, "Order", CUSTOMER_TTL);
    const status = await waitForIngestStatus(page, SALES_NS, ontologyId, jobId, "completed");
    expect(status.status).toBe("completed");
    await expect(page.getByTestId("import-job")).toContainText(/completed/, {
      timeout: 10_000,
    });

    // A browser reload must read the persisted catalog, not re-run the import.
    await page.reload();
    await expect(page.getByRole("heading", { name: /Ontologies \(\d+\)/ })).toBeVisible();
    await expect(page.getByRole("link", { name: ontologyId })).toBeVisible();

    const catalog = await localApi<{
      ontologies: { ontologyId: string; parseStatus?: string }[];
    }>(page, "GET", `/namespaces/${encodeURIComponent(SALES_NS)}/ontologies`);
    expect(catalog.status).toBe(200);
    const registered = catalog.body.ontologies.find((item) => item.ontologyId === ontologyId);
    expect(registered?.parseStatus).toBe("loaded");

    await page.getByRole("link", { name: ontologyId }).click();

    await expect(page.getByTestId("overview-total")).toContainText("Classes: 2");
    await expect(page.getByTestId("overview-total")).toContainText("Object properties: 1");
    await expect(page.getByTestId("overview-total")).toContainText("Data properties: 1");
    await expect(page.getByTestId("overview-properties")).toContainText("orderNumber");
    await expect(page.getByTestId("overview-properties")).toContainText("placedBy");
    await expect(page.getByTestId("overview-properties")).toContainText("Customer");

    await page.getByRole("link", { name: "Order", exact: true }).click();
    await expect(page.getByTestId("class-detail")).toContainText("Order");
    await expect(page.getByTestId("class-edge").filter({ hasText: "placedBy" })).toContainText("Customer");

    const afterRevisions = await localApi<{ items: unknown[] }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/local-model/revisions?ontologyId=${encodeURIComponent(ontologyId)}`,
    );
    const afterReleases = await localApi<{ items: unknown[] }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/local-model/releases`,
    );
    expect(afterRevisions.body.items).toHaveLength(beforeRevisions.body.items.length);
    expect(afterReleases.body.items).toHaveLength(beforeReleases.body.items.length);
    expect(afterReleases.body.activeReleaseId ?? null).toBe(beforeReleases.body.activeReleaseId ?? null);
    // No external/cloud call; only loopback local-api + object store.
    expect(audit.external).toEqual([]);
  });

  test("O02 error Turtle, corrected re-upload, reserved id and governance", async ({ page }) => {
    const audit = installNetworkAudit(page);
    const runId = Date.now().toString(36);
    const badId = `urn:sales:bad:${runId}`;
    const governedId = `urn:sales:governed:${runId}`;
    const raceId = `urn:sales:race:${runId}`;
    const referenceId = `urn:sales:reference:${runId}`;
    const interruptedId = `urn:sales:interrupted:${runId}`;
    await loginThroughKeycloak(page, OWNER, ownerPassword);
    await openLocalOntology(page, SALES_NS);

    // Bad Turtle: the UI must show a real terminal failure, not a fake success.
    const badJobId = await uploadTurtle(page, badId, "Bad", "this is not turtle @@@");
    const failed = await waitForIngestStatus(page, SALES_NS, badId, badJobId, "failed");
    expect(failed.error).toBeTruthy();
    const badCatalog = await localApi<{ ontologies: { ontologyId: string }[] }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/ontologies`,
    );
    expect(badCatalog.body.ontologies.some((item) => item.ontologyId === badId)).toBe(false);

    // Corrected bytes reuse the same ID and leave exactly one registration.
    const fixedJobId = await uploadTurtle(
      page, badId, "Bad corrected", CUSTOMER_TTL, badJobId,
    );
    await waitForIngestStatus(page, SALES_NS, badId, fixedJobId, "completed");
    const fixedCatalog = await localApi<{ ontologies: { ontologyId: string; parseStatus?: string }[] }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/ontologies`,
    );
    const fixedRows = fixedCatalog.body.ontologies.filter((item) => item.ontologyId === badId);
    expect(fixedRows).toHaveLength(1);
    expect(fixedRows[0].parseStatus).toBe("loaded");

    // Caller-supplied derived markers are governed away before the snapshot is stored.
    const governed = await uploadThroughApi(
      page, SALES_NS, governedId, "Governed", GOVERNED_TTL, `${runId}-governed`,
    );
    await waitForIngestStatus(page, SALES_NS, governedId, governed.jobId, "completed");
    const governedRegistration = await registrationIdFor(page, SALES_NS, governedId);
    const vertex = await localApi<{
      isMapped: boolean;
      edges: { predicate: string }[];
    }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/graph/class?uri=${encodeURIComponent("http://example.com/Customer")}&registrationId=${encodeURIComponent(governedRegistration)}`,
    );
    expect(vertex.status).toBe(200);
    expect(vertex.body.isMapped).toBe(false);
    expect(vertex.body.edges.some((edge) => edge.predicate.includes("isMapped"))).toBe(false);

    // The governed-metrics ID is refused before an upload capability is issued.
    const reserved = await issueLocalUpload(page, SALES_NS, {
      filename: "reserved.ttl",
      contentType: "text/turtle",
      ontologyId: RESERVED_ID,
      title: "Reserved",
    });
    expect(reserved.status).toBe(400);

    // Two valid staged uploads for one ID race: two jobs, one registration.
    const racerA = await uploadThroughApi(
      page, SALES_NS, raceId, "Race A", CUSTOMER_TTL, `${runId}-race-a`,
    );
    const racerB = await uploadThroughApi(
      page, SALES_NS, raceId, "Race B", DIFFERENT_TTL, `${runId}-race-b`,
    );
    const statusA = await waitForIngestStatus(page, SALES_NS, raceId, racerA.jobId, "completed");
    const statusB = await waitForIngestStatus(page, SALES_NS, raceId, racerB.jobId, "failed");
    expect(statusA.jobId).not.toBe(statusB.jobId);
    const raceCatalog = await localApi<{ ontologies: { ontologyId: string }[] }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/ontologies`,
    );
    expect(raceCatalog.body.ontologies.filter((item) => item.ontologyId === raceId)).toHaveLength(1);

    // Same clientToken + same parameters replays the original receipt; changing
    // one parameter with that token is a conflict.
    const replay = await submitLocalIngest(page, SALES_NS, raceId, racerA.request);
    expect(replay.status).toBe(202);
    expect(replay.body.result.jobId).toBe(racerA.jobId);
    const changed = await submitLocalIngest(page, SALES_NS, raceId, {
      ...racerA.request,
      title: "Changed title",
    });
    expect(changed.status).toBe(409);

    // A fresh signed PUT is conditional: a second write cannot overwrite the
    // first staged object (a completed job's staging object is cleaned up).
    const overwriteIssue = await issueLocalUpload(page, SALES_NS, {
      filename: "overwrite.ttl",
      contentType: "text/turtle",
      ontologyId: raceId,
      title: "Overwrite probe",
    });
    expect(overwriteIssue.status).toBe(200);
    expect(await putLocalUpload(page, overwriteIssue.body.uploadUrl, CUSTOMER_TTL)).toBe(200);
    expect([409, 412]).toContain(
      await putLocalUpload(page, overwriteIssue.body.uploadUrl, "overwrite"),
    );

    // rdfs:Class stays browsable by reference but is not a discoverable OWL class.
    const reference = await uploadThroughApi(
      page, SALES_NS, referenceId, "Reference", RDFS_CLASS_TTL, `${runId}-reference`,
    );
    await waitForIngestStatus(page, SALES_NS, referenceId, reference.jobId, "completed");
    const referenceOverview = await localApi<{ totalClasses: number }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/graph/ontology-overview?ontologyId=${encodeURIComponent(referenceId)}`,
    );
    expect(referenceOverview.body.totalClasses).toBe(0);
    const referenceRegistration = await registrationIdFor(page, SALES_NS, referenceId);
    const referenceClass = await localApi<{ kind: string }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/graph/class?uri=${encodeURIComponent("http://example.com/ReferenceOnly")}&registrationId=${encodeURIComponent(referenceRegistration)}`,
    );
    expect(referenceClass.status).toBe(200);
    expect(referenceClass.body.kind).toBe("class");
    const publishReference = await localApi(
      page,
      "POST",
      `/namespaces/${encodeURIComponent(SALES_NS)}/local-model/revisions`,
      { registrationId: referenceRegistration, clientToken: `${runId}-reference-revision` },
    );
    expect(publishReference.status, JSON.stringify(publishReference.body)).toBe(409);

    // Reloading mid-flight does not lose the jobId; status is read back from storage.
    const interrupted = await uploadThroughApi(
      page, SALES_NS, interruptedId, "Interrupted", CUSTOMER_TTL, `${runId}-interrupted`,
    );
    await page.reload();
    await openLocalOntology(page, SALES_NS);
    const recovered = await waitForIngestStatus(
      page, SALES_NS, interruptedId, interrupted.jobId, "completed",
    );
    expect(recovered.jobId).toBe(interrupted.jobId);
    expect(audit.external).toEqual([]);
  });

  test("O03 same IRI in two domains stays isolated", async ({ page }) => {
    const audit = installNetworkAudit(page);
    const runId = Date.now().toString(36);
    const sharedId = `urn:shared:order:${runId}`;
    const grantBackup = `${EVIDENCE_DIR}/owner-logistics-grant-${runId}.json`;
    await loginThroughKeycloak(page, OWNER, ownerPassword);

    await openLocalOntology(page, SALES_NS);
    const salesUpload = await uploadThroughApi(
      page, SALES_NS, sharedId, "Sales shared", CUSTOMER_TTL, `${runId}-sales-shared`,
    );
    const salesStatus = await waitForIngestStatus(
      page, SALES_NS, sharedId, salesUpload.jobId, "completed",
    );
    expect(salesStatus.jobId).toBe(salesUpload.jobId);
    await page.reload();
    await expect(page.getByRole("heading", { name: /Ontologies \(\d+\)/ })).toBeVisible();
    await page.getByRole("link", { name: sharedId }).click();
    await expect(page.getByTestId("overview-properties")).toContainText("placedBy");
    await expect(page.getByTestId("overview-properties")).not.toContainText("trackingCode");

    await openLocalOntology(page, LOGISTICS_NS);
    const logisticsUpload = await uploadThroughApi(
      page, LOGISTICS_NS, sharedId, "Logistics shared", DIFFERENT_TTL, `${runId}-logistics-shared`,
    );
    const logisticsStatus = await waitForIngestStatus(
      page, LOGISTICS_NS, sharedId, logisticsUpload.jobId, "completed",
    );
    expect(logisticsStatus.jobId).toBe(logisticsUpload.jobId);
    await page.reload();
    await expect(page.getByRole("heading", { name: /Ontologies \(\d+\)/ })).toBeVisible();
    await page.getByRole("link", { name: sharedId }).click();
    await expect(page.getByTestId("overview-properties")).toContainText("trackingCode");
    await expect(page.getByTestId("overview-properties")).not.toContainText("placedBy");

    const salesOverview = await localApi<{
      objectProperties: { uri: string }[];
    }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/graph/ontology-overview?ontologyId=${encodeURIComponent(sharedId)}`,
    );
    const logisticsOverview = await localApi<{
      objectProperties: { uri: string }[];
      datatypeProperties: { uri: string }[];
    }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(LOGISTICS_NS)}/graph/ontology-overview?ontologyId=${encodeURIComponent(sharedId)}`,
    );
    expect(salesOverview.status).toBe(200);
    expect(logisticsOverview.status).toBe(200);
    expect(salesOverview.body.objectProperties.some((p) => p.uri.endsWith("/placedBy"))).toBe(true);
    expect(logisticsOverview.body.datatypeProperties.some((p) => p.uri.endsWith("/trackingCode"))).toBe(true);
    expect(logisticsOverview.body.objectProperties.some((p) => p.uri.endsWith("/placedBy"))).toBe(false);

    // A sales task/key cannot be addressed through the logistics domain.
    const foreignTask = await localApi(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(LOGISTICS_NS)}/ontologies/${encodeURIComponent(sharedId)}/ingest-status/${salesUpload.jobId}`,
    );
    expect(foreignTask.status).toBe(404);
    const foreignKey = await submitLocalIngest(page, LOGISTICS_NS, sharedId, {
      ...salesUpload.request,
      clientToken: `${runId}-foreign-key`,
    });
    expect([400, 409]).toContain(foreignKey.status);

    // Paging walks every page with maxResults=1 and never repeats a row.
    const salesIds = await listAllOntologyIds(page, SALES_NS);
    const logisticsIds = await listAllOntologyIds(page, LOGISTICS_NS);
    expect(salesIds).toContain(sharedId);
    expect(logisticsIds).toContain(sharedId);

    // With the logistics owner grant removed, the same token is a single-domain
    // token: the direct read of that domain must be denied, then the fixture
    // is restored even if an assertion fails.
    try {
      runGrantFixture("withdraw", LOGISTICS_NS, grantBackup);
      const denied = await localApi(
        page,
        "GET",
        `/namespaces/${encodeURIComponent(LOGISTICS_NS)}/graph/ontology-overview?ontologyId=${encodeURIComponent(sharedId)}`,
      );
      expect(denied.status).toBe(403);
    } finally {
      runGrantFixture("restore", LOGISTICS_NS, grantBackup);
    }
    const restored = await localApi(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(LOGISTICS_NS)}/graph/ontology-overview?ontologyId=${encodeURIComponent(sharedId)}`,
    );
    expect(restored.status).toBe(200);
    expect(audit.external).toEqual([]);
  });

  test("O04 platform reader browses but cannot write", async ({ page }) => {
    const audit = installNetworkAudit(page);
    const runId = Date.now().toString(36);
    const statusBackup = `${EVIDENCE_DIR}/logistics-status-${runId}.json`;
    await loginThroughKeycloak(page, READER, readerPassword);
    await openLocalOntology(page, SALES_NS);
    await expect(page.getByRole("heading", { name: /Ontologies \(\d+\)/ })).toBeVisible();

    const catalog = await localApi<{
      ontologies: { ontologyId: string; registrationId?: string }[];
    }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/ontologies`,
    );
    expect(catalog.status).toBe(200);
    expect(catalog.body.ontologies.length).toBeGreaterThan(0);
    const readId = catalog.body.ontologies[0].ontologyId;
    const overview = await localApi(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/graph/ontology-overview?ontologyId=${encodeURIComponent(readId)}`,
    );
    expect(overview.status).toBe(200);

    const readerIssue = await issueLocalUpload(page, SALES_NS, {
      filename: "reader.ttl",
      contentType: "text/turtle",
      ontologyId: `urn:sales:reader:${runId}`,
      title: "Reader",
    });
    expect(readerIssue.status).toBe(403);
    const readerIngest = await submitLocalIngest(page, SALES_NS, readId, {
      s3Key: "ontology-uploads/foreign.ttl",
      format: "turtle",
      title: "Reader",
      clientToken: `${runId}-reader-ingest`,
    });
    expect(readerIngest.status).toBe(403);
    const readerRevision = await localApi(
      page,
      "POST",
      `/namespaces/${encodeURIComponent(SALES_NS)}/local-model/revisions`,
      {
        registrationId: catalog.body.ontologies[0].registrationId,
        clientToken: `${runId}-reader-revision`,
      },
    );
    expect(readerRevision.status).toBe(403);
    const readerRelease = await localApi(
      page,
      "POST",
      `/namespaces/${encodeURIComponent(SALES_NS)}/local-model/releases`,
      { revisionIds: ["v1"], clientToken: `${runId}-reader-release` },
    );
    expect(readerRelease.status).toBe(403);
    const readerDeploy = await localApi(
      page,
      "POST",
      `/namespaces/${encodeURIComponent(SALES_NS)}/local-model/deployments`,
      { releaseId: "r-none", expectedSeq: 0, clientToken: `${runId}-reader-deploy` },
    );
    expect(readerDeploy.status).toBe(403);

    // Owner positive control on the same origin and API.
    await signOut(page);
    await loginThroughKeycloak(page, OWNER, ownerPassword);
    await openLocalOntology(page, SALES_NS);
    const ownerIssue = await issueLocalUpload(page, SALES_NS, {
      filename: "owner.ttl",
      contentType: "text/turtle",
      ontologyId: `urn:sales:owner:${runId}`,
      title: "Owner",
    });
    expect(ownerIssue.status).toBe(200);

    // Archived domain: reads follow policy, every write is refused.
    try {
      runGrantFixture("archive", LOGISTICS_NS, statusBackup);
      stubOntologyRuntimeConfig(page, true);
      await page.goto(`/namespaces/${LOGISTICS_NS}`);
      const archivedRead = await localApi(
        page,
        "GET",
        `/namespaces/${encodeURIComponent(LOGISTICS_NS)}/ontologies`,
      );
      expect(archivedRead.status).toBe(200);
      const archivedIssue = await issueLocalUpload(page, LOGISTICS_NS, {
        filename: "archived.ttl",
        contentType: "text/turtle",
        ontologyId: `urn:logistics:archived:${runId}`,
        title: "Archived",
      });
      expect(archivedIssue.status).toBe(403);
      const archivedIngest = await submitLocalIngest(page, LOGISTICS_NS, readId, {
        s3Key: "ontology-uploads/archived.ttl",
        format: "turtle",
        title: "Archived",
        clientToken: `${runId}-archived-ingest`,
      });
      expect(archivedIngest.status).toBe(403);
    } finally {
      runGrantFixture("unarchive", LOGISTICS_NS, statusBackup);
    }
    const restoredRead = await localApi(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(LOGISTICS_NS)}/ontologies`,
    );
    expect(restoredRead.status).toBe(200);
    expect(audit.external).toEqual([]);
  });

  test("O05 A/B/C lifecycle, MCP first reads and replay", async ({ page }) => {
    test.setTimeout(600_000);
    const audit = installNetworkAudit(page);
    const runId = Date.now().toString(36);
    const ontologyId = `urn:sales:model:${runId}`;
    const crossClassId = `urn:sales:cross-class:${runId}`;
    const crossPropertyId = `urn:sales:cross-property:${runId}`;
    await loginThroughKeycloak(page, OWNER, ownerPassword);
    await openLocalOntology(page, SALES_NS);

    // A: the browser owns the first publish and the first deployment.
    const jobA = await uploadTurtle(page, ontologyId, "Order A", CUSTOMER_TTL);
    await waitForIngestStatus(page, SALES_NS, ontologyId, jobA, "completed");
    await page.reload();
    await openLocalOntology(page, SALES_NS);
    await page.getByRole("link", { name: ontologyId }).click();
    const registrationId = await registrationIdFor(page, SALES_NS, ontologyId);
    const revisionA = await createRevision(page, SALES_NS, {
      registrationId,
      clientToken: `${runId}-a-revision`,
    });
    expect(revisionA.status, JSON.stringify(revisionA.body)).toBe(201);
    expect(revisionA.body.revisionId).toBe("v1");

    await page.getByRole("tab", { name: "Versions" }).click();
    await page.getByRole("checkbox", { name: `${ontologyId}:v1` }).check();
    await page.getByRole("button", { name: "Publish selected revisions" }).click();
    await expect(page.getByTestId("versions-message")).toContainText(
      /Published release r-[0-9a-f]+/,
    );
    const releaseA = /Published release (r-[0-9a-f]+)/.exec(
      await page.getByTestId("versions-message").innerText(),
    )?.[1];
    expect(releaseA).toBeTruthy();
    // The sales domain may carry deployments from earlier acceptance runs, so
    // every sequence assertion is relative to the pointer before A deploys.
    const releasesBefore = await localApi<{ activeReleaseId?: string | null; updateSeq?: number }>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/local-model/releases`,
    );
    expect(releasesBefore.status, JSON.stringify(releasesBefore.body)).toBe(200);
    const seq0 = releasesBefore.body.updateSeq ?? 0;
    runSlotReclaim();
    await page.getByRole("button", { name: "Deploy" }).click();
    await waitForReleaseState(page, SALES_NS, releaseA!, seq0 + 1);

    await page.reload();
    await openLocalOntology(page, SALES_NS);
    await page.getByRole("tab", { name: "Versions" }).click();
    await expect(page.getByText(/Active release:/)).toContainText(releaseA!);
    const readA = await mcpDescribeSchema(SALES_NS, 501);
    expect(readA.httpStatus).toBe(200);
    expect(readA.state).toBe("OK");
    expect(readA.ontologyVersion).toBe(releaseA);
    expect(readA.properties).toContain("orderNumber");
    expect(readA.properties).toContain("placedBy");
    expect(readA.properties).not.toContain("orderDate");

    // B: an explicit, staged new revision. The reference registration must
    // keep the original A snapshot even after B becomes the active model.
    const stagedB = await stageTurtle(
      page,
      SALES_NS,
      ontologyId,
      "Order B staged",
      ORDER_DATE_TTL,
      `${runId}-b-stage-token`,
    );
    const revisionBodyB = {
      registrationId,
      baseRevisionId: "v1",
      s3Key: stagedB,
      clientToken: `${runId}-b-revision`,
    };
    const revisionB = await createRevision(page, SALES_NS, revisionBodyB);
    expect(revisionB.status, JSON.stringify(revisionB.body)).toBe(201);
    expect(revisionB.body.revisionId).toBe("v2");
    const revisionBReplay = await createRevision(page, SALES_NS, revisionBodyB);
    expect(revisionBReplay.status).toBe(201);
    expect(revisionBReplay.body.revisionId).toBe("v2");
    const revisionBChanged = await createRevision(page, SALES_NS, {
      ...revisionBodyB,
      baseRevisionId: "v9",
    });
    expect(revisionBChanged.status).toBe(409);

    const referenceOverview = await localApi<Record<string, unknown>>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/graph/ontology-overview?ontologyId=${encodeURIComponent(ontologyId)}`,
    );
    expect(referenceOverview.status).toBe(200);
    expect(JSON.stringify(referenceOverview.body)).not.toContain("orderDate");

    const releaseBodyB = {
      revisionIds: [`${ontologyId}:v2`],
      clientToken: `${runId}-b-release`,
    };
    const releaseB = await createRelease(
      page,
      SALES_NS,
      releaseBodyB.revisionIds,
      releaseBodyB.clientToken,
    );
    expect(releaseB.status, JSON.stringify(releaseB.body)).toBe(201);
    expect(releaseB.body.activeReleaseId).toBe(releaseA);
    expect(releaseB.body.updateSeq).toBe(seq0 + 1);
    const releaseBReplay = await createRelease(
      page,
      SALES_NS,
      releaseBodyB.revisionIds,
      releaseBodyB.clientToken,
    );
    expect(releaseBReplay.status).toBe(201);
    expect(releaseBReplay.body.releaseId).toBe(releaseB.body.releaseId);
    const releaseBChanged = await createRelease(
      page,
      SALES_NS,
      [`${ontologyId}:v1`],
      releaseBodyB.clientToken,
    );
    expect(releaseBChanged.status).toBe(409);

    // Publishing B alone must not move the active version or expose orderDate.
    const readAfterPublishB = await mcpDescribeSchema(SALES_NS, 502);
    expect(readAfterPublishB.state).toBe("OK");
    expect(readAfterPublishB.ontologyVersion).toBe(releaseA);
    expect(readAfterPublishB.properties).not.toContain("orderDate");

    // Two independent deployments race for the same sequence. At most one
    // may switch; the in-flight read must still describe a complete version.
    // The loser also contends for the single free slot and may fail on it.
    runSlotReclaim();
    const [deployFirst, deploySecond, inFlight] = await Promise.all([
      createDeployment(
        page,
        SALES_NS,
        releaseB.body.releaseId,
        seq0 + 1,
        `${runId}-deploy-b-1`,
      ),
      createDeployment(
        page,
        SALES_NS,
        releaseB.body.releaseId,
        seq0 + 1,
        `${runId}-deploy-b-2`,
      ),
      mcpDescribeSchema(SALES_NS, 503),
    ]);
    expect(inFlight.state).toBe("OK");
    expect([releaseA, releaseB.body.releaseId]).toContain(
      inFlight.ontologyVersion,
    );
    const accepted = [deployFirst, deploySecond].filter(
      (item) => item.status === 202,
    );
    expect(accepted.length).toBeGreaterThan(0);
    const terminals = await Promise.all(
      accepted.map((item) =>
        waitForDeployment(page, SALES_NS, item.body.deploymentId),
      ),
    );
    expect(
      terminals.filter((item) => item.status === "completed"),
    ).toHaveLength(1);
    await waitForReleaseState(page, SALES_NS, releaseB.body.releaseId, seq0 + 2);

    await page.reload();
    await openLocalOntology(page, SALES_NS);
    await page.getByRole("tab", { name: "Versions" }).click();
    await expect(page.getByText(/Active release:/)).toContainText(
      releaseB.body.releaseId,
    );
    const readB = await mcpDescribeSchema(SALES_NS, 504);
    expect(readB.state).toBe("OK");
    expect(readB.ontologyVersion).toBe(releaseB.body.releaseId);
    expect(readB.properties).toContain("orderDate");

    // C: a larger three-graph manifest with a property whose domain and range
    // live in different graphs. Publishing is allowed, but a stale deployment
    // sequence must not switch the active version.
    const crossClassUpload = await uploadThroughApi(
      page,
      SALES_NS,
      crossClassId,
      "Cross class",
      CROSS_CLASS_TTL,
      `${runId}-cross-class`,
    );
    const crossPropertyUpload = await uploadThroughApi(
      page,
      SALES_NS,
      crossPropertyId,
      "Cross property",
      CROSS_PROPERTY_TTL,
      `${runId}-cross-property`,
    );
    await waitForIngestStatus(
      page,
      SALES_NS,
      crossClassId,
      crossClassUpload.jobId,
      "completed",
    );
    await waitForIngestStatus(
      page,
      SALES_NS,
      crossPropertyId,
      crossPropertyUpload.jobId,
      "completed",
    );
    const crossClassRegistration = await registrationIdFor(
      page,
      SALES_NS,
      crossClassId,
    );
    const crossPropertyRegistration = await registrationIdFor(
      page,
      SALES_NS,
      crossPropertyId,
    );
    const crossClassRevision = await createRevision(page, SALES_NS, {
      registrationId: crossClassRegistration,
      clientToken: `${runId}-cross-class-revision`,
    });
    expect(crossClassRevision.status).toBe(201);
    const crossPropertyRevision = await createRevision(page, SALES_NS, {
      registrationId: crossPropertyRegistration,
      clientToken: `${runId}-cross-property-revision`,
    });
    expect(crossPropertyRevision.status).toBe(201);

    const releaseCIds = [
      `${ontologyId}:v2`,
      `${crossClassId}:v1`,
      `${crossPropertyId}:v1`,
    ];
    const releaseC = await createRelease(
      page,
      SALES_NS,
      releaseCIds,
      `${runId}-c-release`,
    );
    expect(releaseC.status, JSON.stringify(releaseC.body)).toBe(201);
    const releaseCReplay = await createRelease(
      page,
      SALES_NS,
      releaseCIds,
      `${runId}-c-release`,
    );
    expect(releaseCReplay.status).toBe(201);
    expect(releaseCReplay.body.releaseId).toBe(releaseC.body.releaseId);
    const staleC = await createDeployment(
      page,
      SALES_NS,
      releaseC.body.releaseId,
      seq0,
      `${runId}-c-deploy`,
    );
    expect(staleC.status).toBe(409);
    await waitForReleaseState(page, SALES_NS, releaseB.body.releaseId, seq0 + 2);

    const readBFinal = await mcpDescribeSchema(SALES_NS, 505);
    expect(readBFinal.state).toBe("OK");
    expect(readBFinal.ontologyVersion).toBe(releaseB.body.releaseId);
    expect(readBFinal.properties).toContain("orderDate");
    expect(readBFinal.properties).not.toContain("linkedCustomer");
    const referenceAfterC = await localApi<Record<string, unknown>>(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(SALES_NS)}/graph/ontology-overview?ontologyId=${encodeURIComponent(ontologyId)}`,
    );
    expect(JSON.stringify(referenceAfterC.body)).not.toContain("orderDate");
    expect(audit.external).toEqual([]);
  });

  test("O06 dependency failure, revocation and receipt replay", async ({ page }) => {
    test.setTimeout(600_000);
    const audit = installNetworkAudit(page);
    const runId = Date.now().toString(36);
    const ontologyId = `urn:sales:recovery:${runId}`;
    await loginThroughKeycloak(page, OWNER, ownerPassword);
    await openLocalOntology(page, SALES_NS);

    // 1. The authorization and namespace-state dependency (the ExtendDB at
    // :18080) is really stopped. Every entry call fails closed, nothing is
    // issued, and the UI shows the outage instead of stale catalog data.
    const grantBackup = `${EVIDENCE_DIR}/owner-sales-grant-${runId}.json`;
    try {
      stopAuthExtendDb();
      const outageList = await localApi(
        page,
        "GET",
        `/namespaces/${encodeURIComponent(SALES_NS)}/ontologies?maxResults=1`,
      );
      expect(outageList.status).toBe(503);
      const outageUpload = await issueLocalUpload(page, SALES_NS, {
        filename: "blocked.ttl",
        contentType: "text/turtle",
        ontologyId,
        title: "Blocked during outage",
      });
      expect(outageUpload.status).toBe(503);
      expect(JSON.stringify(outageUpload.body)).not.toContain("uploadUrl");
      // The entry refuses to render a catalog: the namespace shell cannot
      // read its metadata, so no workbench and no stale success appears.
      await page.reload();
      await expect(page.getByText("Catalog")).toHaveCount(0);
    } finally {
      startAuthExtendDb();
    }
    await waitUntilRecovered(page, SALES_NS);

    // 2. Recovery needs no cache wait or index convergence: the first request
    // after the dependency returns is judged by current permissions and the
    // very next upload ingests normally.
    const recoveryUpload = await uploadThroughApi(
      page,
      SALES_NS,
      ontologyId,
      "Recovery probe",
      GOVERNED_TTL,
      `${runId}-recovery`,
    );
    await waitForIngestStatus(page, SALES_NS, ontologyId, recoveryUpload.jobId, "completed");
    const registrationId = await registrationIdFor(page, SALES_NS, ontologyId);
    const revision = await createRevision(page, SALES_NS, {
      registrationId,
      clientToken: `${runId}-revision`,
    });
    expect(revision.status, JSON.stringify(revision.body)).toBe(201);
    const release = await createRelease(page, SALES_NS, [`${ontologyId}:v1`], `${runId}-release`);
    expect(release.status, JSON.stringify(release.body)).toBe(201);
    const releasesPath = `/namespaces/${encodeURIComponent(SALES_NS)}/local-model/releases`;
    const beforeRevocation = await localApi<{ activeReleaseId?: string | null; updateSeq?: number }>(
      page,
      "GET",
      releasesPath,
    );
    expect(beforeRevocation.status).toBe(200);

    // 3. Revoked owner: the gate refuses reads, issuance and deployment
    // submission, and the active pointer cannot move.
    try {
      runGrantFixture("withdraw", SALES_NS, grantBackup);
      const deniedRead = await localApi(
        page,
        "GET",
        `/namespaces/${encodeURIComponent(SALES_NS)}/graph/ontology-overview?ontologyId=${encodeURIComponent(ontologyId)}`,
      );
      expect(deniedRead.status).toBe(403);
      const deniedUpload = await issueLocalUpload(page, SALES_NS, {
        filename: "revoked.ttl",
        contentType: "text/turtle",
        ontologyId: `urn:sales:revoked:${runId}`,
        title: "Blocked while revoked",
      });
      expect(deniedUpload.status).toBe(403);
      expect(JSON.stringify(deniedUpload.body)).not.toContain("uploadUrl");
      const deniedDeploy = await createDeployment(
        page,
        SALES_NS,
        release.body.releaseId,
        beforeRevocation.body.updateSeq ?? 0,
        `${runId}-deploy-denied`,
      );
      expect(deniedDeploy.status).toBe(403);
    } finally {
      runGrantFixture("restore", SALES_NS, grantBackup);
    }
    const afterRestore = await localApi<{ activeReleaseId?: string | null; updateSeq?: number }>(
      page,
      "GET",
      releasesPath,
    );
    expect(afterRestore.status).toBe(200);
    expect(afterRestore.body.activeReleaseId).toBe(beforeRevocation.body.activeReleaseId);
    expect(afterRestore.body.updateSeq).toBe(beforeRevocation.body.updateSeq);

    // 4. The lost-receipt replay (D3): the same clientToken after completion
    // returns the original 202 receipt and never re-executes the switch.
    runSlotReclaim();
    const deploySeq = afterRestore.body.updateSeq ?? 0;
    const deployment = await createDeployment(
      page,
      SALES_NS,
      release.body.releaseId,
      deploySeq,
      `${runId}-deploy-r`,
    );
    expect(deployment.status).toBe(202);
    const terminal = await waitForDeployment(page, SALES_NS, deployment.body.deploymentId);
    expect(terminal.status).toBe("completed");
    const replay = await createDeployment(
      page,
      SALES_NS,
      release.body.releaseId,
      deploySeq,
      `${runId}-deploy-r`,
    );
    expect(replay.status, JSON.stringify(replay.body)).toBe(202);
    expect(replay.body.deploymentId).toBe(deployment.body.deploymentId);
    const afterReplay = await localApi<{ activeReleaseId?: string | null; updateSeq?: number }>(
      page,
      "GET",
      releasesPath,
    );
    expect(afterReplay.status).toBe(200);
    expect(afterReplay.body.activeReleaseId).toBe(release.body.releaseId);
    expect(afterReplay.body.updateSeq).toBe(deploySeq + 1);

    // 5. D2: a deployment task read from another namespace stays isolated.
    const foreignDeployment = await localApi(
      page,
      "GET",
      `/namespaces/${encodeURIComponent(LOGISTICS_NS)}/local-model/deployments/${encodeURIComponent(deployment.body.deploymentId)}`,
    );
    expect(foreignDeployment.status).toBe(404);
    expect(audit.external).toEqual([]);
  });
});
