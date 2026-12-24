// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * N09 — ontology handoff on UI-created namespaces (task 5.1).
 *
 * The namespaces created through the native console in N03 are opened on the
 * native ontology pages against the loopback entry, with no extra seeding or
 * coa-local-api registration: the read-only ontology API reports the new
 * domains as recognized but unpublished, and access is isolated per domain
 * (steward reads alpha's ontology while beta denies it; the analyst —
 * schema-blind by role — can never see alpha's ontology at all).
 */
import { mkdirSync, writeFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import {
  adminUser,
  apiOrigin,
  fetchAs,
  installExternalAudit,
  liveEnabled,
  loginThroughKeycloak,
  outsiderUser,
  pageIdToken,
  readUiNamespacesManifest,
  signOut,
  stewardUser,
  sweepDomainGrants,
  stewardEmail,
  outsiderEmail,
  type UiNamespaceRef,
} from "./helpers";

test.skip(
  !liveEnabled,
  "COA_NNI_TEST_PASSWORD is required for live browser acceptance",
);

const evidenceDir =
  process.env.COA_NNI_EVIDENCE_DIR ??
  `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/browser`;
const ontologyPath = `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/ui-ontology-handoff.json`;

async function shot(page: Page, name: string): Promise<void> {
  await page.screenshot({ path: `${evidenceDir}/${name}.png`, fullPage: true });
}

/**
 * Read-only ontology API read with the page's own ID token; returns the
 * parsed JSON body (2xx expected) together with the status.
 */
async function fetchOntologyJson(
  page: Page,
  path: string,
): Promise<{ status: number; body: Record<string, unknown> }> {
  return page.evaluate(
    async ({ origin, token, path }) => {
      const response = await fetch(`${origin}${path}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const body = await response.json().catch(() => ({}));
      return { status: response.status, body };
    },
    { origin: apiOrigin, token: await pageIdToken(page), path },
  );
}

/** The native ontology page shows the unpublished empty state. */
async function expectUnpublishedOntology(
  page: Page,
  ns: UiNamespaceRef,
): Promise<void> {
  await page.goto(`/namespaces/${ns.id}/ontology?tab=versions`);
  await expect(
    page.getByRole("heading", { name: /^induction/i }),
  ).toBeVisible();
  await expect(
    page.getByText(
      /^No versions yet\. Accepting a proposal publishes version 1\.$/i,
    ),
  ).toBeVisible();
  await shot(page, `n09-${ns.name}-ontology-unpublished`);
}

test("N09 native ontology handoff: recognized, unpublished, isolated", async ({
  page,
}) => {
  const external = installExternalAudit(page);
  mkdirSync(evidenceDir, { recursive: true });
  const { alpha, beta } = readUiNamespacesManifest();

  // Preconditions: steward data-steward on alpha (viewOntology), analyst on
  // beta (no viewOntology anywhere — the schema-blind role by design).
  await loginThroughKeycloak(page, adminUser);
  await sweepDomainGrants(page, [stewardEmail, outsiderEmail]);
  await page.evaluate(
    async ({ origin, token, alphaId, stewardEmail, betaId, outsiderEmail }) => {
      const headers = {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      };
      for (const target of [
        { nsId: alphaId, email: stewardEmail, role: "data-steward" },
        { nsId: betaId, email: outsiderEmail, role: "data-analyst" },
      ]) {
        const created = await fetch(
          `${origin}/namespaces/${target.nsId}/grants`,
          {
            method: "POST",
            headers,
            body: JSON.stringify({
              principalType: "User",
              principalId: target.email,
              role: target.role,
            }),
          },
        );
        if (created.status !== 201 && created.status !== 409)
          throw new Error(`ensure grant -> ${created.status}`);
        await created.arrayBuffer().catch(() => undefined);
      }
    },
    {
      origin: apiOrigin,
      token: await pageIdToken(page),
      alphaId: alpha.id,
      stewardEmail,
      betaId: beta.id,
      outsiderEmail,
    },
  );

  // Platform admin: both UI-created domains are recognized on the native
  // ontology page and unpublished on the read-only API, with no seeding.
  await expectUnpublishedOntology(page, alpha);
  await expectUnpublishedOntology(page, beta);
  const adminReads: Record<string, unknown> = {};
  for (const ns of [alpha, beta]) {
    const versions = await fetchOntologyJson(
      page,
      `/namespaces/${ns.id}/ontology/versions`,
    );
    expect(versions.status).toBe(200);
    expect(versions.body.versions).toEqual([]);
    expect(versions.body.activeVersion).toBeNull();
    expect(versions.body.servingDeployment).toBeNull();
    const schema = await fetchOntologyJson(page, `/namespaces/${ns.id}/schema`);
    expect(schema.status).toBe(200);
    expect(schema.body.classes).toEqual([]);
    expect(schema.body.namespace).toBe(ns.id);
    expect(schema.body.ontologyVersion).toBe("");
    adminReads[ns.name] = {
      ontologyVersions: versions.body,
      schema: schema.body,
    };
  }
  await signOut(page);

  // Steward (data-steward on alpha only): alpha's ontology loads and the
  // read-only API authorizes; beta's ontology page denies and the API
  // refuses the same cross-domain read.
  await loginThroughKeycloak(page, stewardUser);
  await expectUnpublishedOntology(page, alpha);
  expect(
    await fetchAs(page, {
      method: "GET",
      path: `/namespaces/${alpha.id}/ontology/versions`,
    }),
  ).toBe(200);
  expect(
    await fetchAs(page, { method: "GET", path: `/namespaces/${alpha.id}/schema` }),
  ).toBe(200);

  await page.goto(`/namespaces/${beta.id}/ontology`);
  await expect(
    page.getByText(/doesn't include access to this namespace's ontology\./i),
  ).toBeVisible();
  await shot(page, "n09-steward-beta-denied");
  expect(
    await fetchAs(page, {
      method: "GET",
      path: `/namespaces/${beta.id}/ontology/versions`,
    }),
  ).toBe(403);
  expect(
    await fetchAs(page, { method: "GET", path: `/namespaces/${beta.id}/schema` }),
  ).toBe(403);
  await signOut(page);

  // Analyst (data-analyst on beta only): schema-blind by role, so beta's own
  // ontology page shows the same gate; alpha stays fully denied with no data.
  await loginThroughKeycloak(page, outsiderUser);
  await page.goto(`/namespaces/${alpha.id}/ontology`);
  await expect(
    page.getByText(/doesn't include access to this namespace's ontology\./i),
  ).toBeVisible();
  await shot(page, "n09-analyst-alpha-denied");
  expect(
    await fetchAs(page, {
      method: "GET",
      path: `/namespaces/${alpha.id}/ontology/versions`,
    }),
  ).toBe(403);
  expect(
    await fetchAs(page, { method: "GET", path: `/namespaces/${alpha.id}/schema` }),
  ).toBe(403);
  // The analyst's own domain still authorizes ordinary reads — the denial is
  // ontology-scoped, not a broken identity or namespace reference.
  expect(
    await fetchAs(page, { method: "GET", path: `/namespaces/${beta.id}` }),
  ).toBe(200);
  expect(
    await fetchAs(page, {
      method: "GET",
      path: `/namespaces/${beta.id}/ontology/versions`,
    }),
  ).toBe(403);

  writeFileSync(
    ontologyPath,
    JSON.stringify(
      {
        alpha: { id: alpha.id, name: alpha.name },
        beta: { id: beta.id, name: beta.name },
        adminReads,
        steward: { alphaOntology: 200, betaOntology: 403 },
        analyst: { alphaOntology: 403, betaDetail: 200, betaOntology: 403 },
        apiOrigin,
      },
      null,
      2,
    ),
  );
  expect(external.external).toEqual([]);
});
