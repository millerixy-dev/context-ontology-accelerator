// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * N10 — restart persistence (task 5.2).
 *
 * The entry assembly (native control-plane routes + the stateless namespace
 * compat listener) was stopped and started again with the persistent native
 * tables and PostgreSQL-backed ExtendDB data retained. The two namespaces the
 * native console created in N03 are read back through the native UI with the
 * exact identity fields, project reference, personnel grants and ontology-page
 * state they had before the restart; a domain member still reads its own
 * namespace while the second domain denies it, and every native error response
 * is asserted as an error (never treated as success).
 */
import { mkdirSync, writeFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import {
  adminUser,
  apiOrigin,
  installExternalAudit,
  liveEnabled,
  loginThroughKeycloak,
  outsiderEmail,
  pageIdToken,
  readUiNamespacesManifest,
  signOut,
  stewardEmail,
  stewardUser,
  type UiNamespaceRef,
} from "./helpers";

test.skip(
  !liveEnabled,
  "COA_NNI_TEST_PASSWORD is required for live browser acceptance",
);

const evidenceDir =
  process.env.COA_NNI_EVIDENCE_DIR ??
  `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/browser`;
const persistencePath = `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/restart-persistence.json`;

async function shot(page: Page, name: string): Promise<void> {
  await page.screenshot({ path: `${evidenceDir}/${name}.png`, fullPage: true });
}

/** Full authenticated GET from inside the page session. */
async function fetchJson(page: Page, path: string): Promise<Record<string, unknown>> {
  return page.evaluate(
    async ({ origin, token, path }) => {
      const response = await fetch(`${origin}${path}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const body = await response.json().catch(() => ({}));
      return { status: response.status, ...body };
    },
    { origin: apiOrigin, token: await pageIdToken(page), path },
  );
}

/** The native detail page renders the namespace's identity fields. */
async function expectDetailPage(page: Page, ns: UiNamespaceRef): Promise<void> {
  await page.goto(`/namespaces/${ns.id}`);
  await expect(
    page.getByRole("heading", {
      name: ns.displayName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"),
    }),
  ).toBeVisible();
  const summary = page.getByRole("main");
  await expect(summary.getByText(ns.owner)).toBeVisible();
  await expect(summary.getByText(/English|Japanese/i)).toBeVisible();
  await expect(summary.getByText(/^Active$/i)).toBeVisible();
  await shot(page, `n10-${ns.name}-detail`);
}

/** The native ontology page still opens on the unpublished empty state. */
async function expectUnpublishedOntology(page: Page, ns: UiNamespaceRef): Promise<void> {
  await page.goto(`/namespaces/${ns.id}/ontology?tab=versions`);
  await expect(page.getByRole("heading", { name: /^induction/i })).toBeVisible();
  await expect(
    page.getByText(
      /^No versions yet\. Accepting a proposal publishes version 1\.$/i,
    ),
  ).toBeVisible();
  await shot(page, `n10-${ns.name}-ontology-unpublished`);
}

test("N10 restart persistence: identity, grants and ontology read-back", async ({
  page,
}) => {
  const external = installExternalAudit(page);
  mkdirSync(evidenceDir, { recursive: true });
  const { alpha, beta } = readUiNamespacesManifest();

  await loginThroughKeycloak(page, adminUser);

  const readBack: Record<string, unknown> = {};
  for (const ns of [alpha, beta]) {
    const detail = await fetchJson(page, `/namespaces/${ns.id}`);
    expect(detail.status).toBe(200);
    const namespace = (detail.namespace ?? {}) as Record<string, unknown>;
    expect(namespace.namespaceId).toBe(ns.id);
    expect(namespace.name).toBe(ns.name);
    expect(namespace.displayName).toBe(ns.displayName);
    expect(namespace.language).toBe(ns.language);
    expect(namespace.owner).toBe(ns.owner);
    expect(namespace.status).toBe("ACTIVE");
    // The UUID-derived compat project reference survived the restart.
    expect(namespace.dataZoneProjectId).toBe(ns.id);
    readBack[ns.name] = { namespace, grants: (await fetchJson(page, `/namespaces/${ns.id}/grants`)).grants };

    await expectDetailPage(page, ns);
    await expectUnpublishedOntology(page, ns);
  }

  // Personnel grants: the owner grant from creation and the domain roles
  // granted through the native Permissions pages are all still in force.
  const grants = readBack[alpha.name] as { grants?: { principalId?: string; role?: string }[] };
  const betaGrants = readBack[beta.name] as { grants?: { principalId?: string; role?: string }[] };
  expect(grants.grants?.some((g) => g.principalId === stewardEmail && g.role === "data-steward")).toBe(true);
  expect(
    grants.grants?.some((g) => g.principalId === `${adminUser}@example.com` && g.role === "namespace-owner"),
  ).toBe(true);
  expect(betaGrants.grants?.some((g) => g.principalId === outsiderEmail && g.role === "data-analyst")).toBe(true);
  expect(
    betaGrants.grants?.some((g) => g.principalId === `${adminUser}@example.com` && g.role === "namespace-owner"),
  ).toBe(true);
  await shot(page, "n10-alpha-members");
  await page.goto(`/namespaces/${alpha.id}/permissions`);
  await shot(page, "n10-alpha-permissions");

  await signOut(page);

  // The domain member's authorization survived the restart, and the second
  // domain still denies: native error responses stay errors.
  await loginThroughKeycloak(page, stewardUser);
  expect(
    await page.evaluate(
      async ({ origin, token, alphaId }) => {
        const response = await fetch(`${origin}/namespaces/${alphaId}`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        return response.status;
      },
      { origin: apiOrigin, token: await pageIdToken(page), alphaId: alpha.id },
    ),
  ).toBe(200);
  expect(
    await page.evaluate(
      async ({ origin, token, alphaId }) => {
        const response = await fetch(
          `${origin}/namespaces/${alphaId}/ontology/versions`,
          { headers: { Authorization: `Bearer ${token}` } },
        );
        return response.status;
      },
      { origin: apiOrigin, token: await pageIdToken(page), alphaId: alpha.id },
    ),
  ).toBe(200);

  await page.goto(`/namespaces/${beta.id}`);
  await expect(
    page.getByRole("heading", {
      name: beta.displayName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"),
    }),
  ).toHaveCount(0);
  await shot(page, "n10-steward-beta-denied");
  expect(
    await page.evaluate(
      async ({ origin, token, betaId }) => {
        const response = await fetch(`${origin}/namespaces/${betaId}`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        return response.status;
      },
      { origin: apiOrigin, token: await pageIdToken(page), betaId: beta.id },
    ),
  ).toBe(403);

  writeFileSync(
    persistencePath,
    JSON.stringify(
      {
        restarted: {
          entry: "api entry :8337 (native authorizer + control-plane routes)",
          compat: "namespace compat listener :8338 (same process)",
          retained: "native ExtendDB tables and PostgreSQL data, no reseed",
        },
        readBack,
        external: external.external,
      },
      null,
      2,
    ),
  );
  expect(external.external).toEqual([]);
});
