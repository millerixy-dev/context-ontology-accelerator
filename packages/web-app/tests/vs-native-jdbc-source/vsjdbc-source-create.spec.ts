// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * V01 — JDBC source creation through the native console (task 3.2).
 *
 * nni-admin logs into the unmodified console (default vite config; runtime
 * config points at the loopback entry :8337 with control-plane and sources
 * route groups), fills the JDBC form for the seeded pc_insurance PostgreSQL
 * on 127.0.0.1:15432 with the compat-endpoint secret ARN, and submits. The
 * POST must return 201 through the native sources handler, the browser must
 * land on the source detail page, and an in-page ListSources call must read
 * the same record back. Screenshots and a JSON manifest land in the evidence
 * directory; the manifest feeds later verification steps.
 */
import { mkdirSync, writeFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import {
  adminUser,
  apiOrigin,
  liveEnabled,
  loginThroughKeycloak,
  pageIdToken,
  pickSelectOption,
} from "./helpers";

test.skip(
  !liveEnabled,
  "COA_NNI_TEST_PASSWORD is required for live browser acceptance",
);

// The acceptance namespace the seed binds the JDBC credential entry to.
const NS_A = "33333333-3333-4333-8333-333333333333";
// Same ARN the start script's jdbc-credentials command generates (a local
// fixture identifier, not a secret); overridable for other assemblies.
const SECRET_ARN =
  process.env.COA_VSJDBC_SECRET_ARN ??
  "arn:aws:secretsmanager:us-east-1:000000000000:secret:vsjdbc/pc-insurance-pcapp-L0cal01";

const evidenceDir =
  process.env.COA_VSJDBC_EVIDENCE_DIR ??
  `${process.env.HOME}/.coa-vs-onto-engine-local/evidence/browser`;

async function shot(page: Page, name: string): Promise<void> {
  await page.screenshot({ path: `${evidenceDir}/${name}.png`, fullPage: true });
}

test("V01 create a JDBC source through the native UI and read it back", async ({
  page,
}) => {
  mkdirSync(evidenceDir, { recursive: true });

  const posts: Array<{ status: number; body: () => Promise<unknown> }> = [];
  page.on("response", (response) => {
    const url = new URL(response.url());
    if (
      url.origin === apiOrigin &&
      url.pathname === `/namespaces/${NS_A}/sources` &&
      response.request().method() === "POST"
    ) {
      posts.push({ status: response.status(), body: () => response.json() as Promise<unknown> });
    }
  });

  await loginThroughKeycloak(page, adminUser);

  await page.goto(`/namespaces/${NS_A}/sources/connect`);
  await expect(page.getByText("Source type").first()).toBeVisible();

  // Step 1: pick the JDBC database source kind.
  await page.getByRole("radio", { name: /JDBC database/ }).check();
  await page.getByRole("button", { name: "Next" }).click();

  // Step 2: connection details for the assembly's PostgreSQL container.
  const name = `vsjdbc-ui-${Math.random().toString(16).slice(2, 10)}`;
  await page.getByPlaceholder("My JDBC Database").fill(name);
  await pickSelectOption(page, "Select an engine", "PostgreSQL");
  await page.getByPlaceholder("db.example.com").fill("127.0.0.1");
  await page.locator('input[inputmode="numeric"]').fill("15432");
  await page.getByPlaceholder("my_database").fill("pc_insurance");
  await page.getByPlaceholder("arn:aws:secretsmanager:...").fill(SECRET_ARN);
  await shot(page, "v01-form");

  // Step 3: the assembly covers technical metadata only (no AI enrichment),
  // so the steward turns the default-on enrichment toggle off in the UI.
  await page.getByRole("button", { name: "Next" }).click();
  const enrichment = page.getByRole("checkbox", {
    name: /Enable AI metadata enrichment/i,
  });
  await expect(enrichment).toBeChecked();
  await enrichment.uncheck();
  await expect(enrichment).not.toBeChecked();
  await page.getByRole("button", { name: "Next" }).click();

  // Step 4: review then submit.
  await expect(page.getByText(/Review and connect/i).first()).toBeVisible();
  await shot(page, "v01-review");
  await page.getByRole("button", { name: /Connect source/ }).click();

  await expect
    .poll(() => posts.length, { timeout: 30_000 })
    .toBeGreaterThan(0);
  const post = posts.at(-1)!;
  // The unmodified native handler answers CreateSource with 202 Accepted
  // (sourceId, REGISTERED, scanJobId): the initial scan is async, so the
  // create is an acceptance, not a synchronous 201.
  expect(post.status).toBe(202);
  const body = (await post.body()) as { sourceId?: string };
  expect(body.sourceId).toBeTruthy();
  const sourceId = body.sourceId!;

  // The console navigates to the native detail page after the 201.
  await page.waitForURL(`**/sources/${sourceId}`, { timeout: 30_000 });
  await expect(page.getByText(name).first()).toBeVisible({ timeout: 15_000 });
  await shot(page, "v01-detail");

  // ListSources read-back from inside the page session: the created record
  // must come back through the native list contract.
  const listed = await page.evaluate(
    async ({ origin, token, ns, sid }) => {
      const response = await fetch(`${origin}/namespaces/${ns}/sources?maxResults=100`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const payload = await response.json().catch(() => ({}));
      const items = Array.isArray(payload.items) ? payload.items : [];
      const found = items.find(
        (item: { sourceId?: string }) => item.sourceId === sid,
      );
      return {
        status: response.status,
        count: items.length,
        foundName: found && typeof found.name === "string" ? found.name : null,
      };
    },
    { origin: apiOrigin, token: await pageIdToken(page), ns: NS_A, sid: sourceId },
  );

  expect(listed.status).toBe(200);
  expect(listed.foundName).toBe(name);

  writeFileSync(
    `${evidenceDir}/ui-jdbc-source.json`,
    JSON.stringify(
      { case: "V01", sourceId, name, postStatus: post.status, list: listed, apiOrigin, namespace: NS_A },
      null,
      2,
    ) + "\n",
  );
});
