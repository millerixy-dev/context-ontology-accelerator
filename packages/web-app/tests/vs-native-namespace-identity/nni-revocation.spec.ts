// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * N08 — revocation and grant convergence in live sessions (task 4.3).
 *
 * The entry runs with ROLES_CACHE_TTL_SECONDS=0 (declared via
 * COA_NNI_EXPECT_ROLES_CACHE_TTL), so the in-process authorizer role cache
 * never serves a stale grant. This test measures the real convergence
 * windows the backend shows a live session: a new grant taking effect, one
 * of two grants being revoked while the other still authorizes, and the
 * unique grant being revoked — all without the steward ever re-logging in,
 * then account-switch isolation and a steward re-login for consistency.
 */
import { mkdirSync, writeFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import {
  adminEmail,
  adminUser,
  apiOrigin,
  fetchAs,
  installExternalAudit,
  liveEnabled,
  listGrantsAs,
  loginThroughKeycloak,
  outsiderEmail,
  outsiderUser,
  pageIdToken,
  readUiNamespacesManifest,
  signOut,
  stewardEmail,
  stewardUser,
  sweepDomainGrants,
} from "./helpers";

test.skip(
  !liveEnabled,
  "COA_NNI_TEST_PASSWORD is required for live browser acceptance",
);

const evidenceDir =
  process.env.COA_NNI_EVIDENCE_DIR ??
  `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/browser`;
const convergencePath = `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/ui-revocation-convergence.json`;

async function shot(page: Page, name: string): Promise<void> {
  await page.screenshot({ path: `${evidenceDir}/${name}.png`, fullPage: true });
}

/**
 * Poll one authenticated request from inside the page session until it
 * returns ``want``. Every non-matching status is kept as the observed stale
 * sequence, so the recorded window shows exactly what the backend denied or
 * allowed before converging.
 */
async function pollStatus(
  page: Page,
  options: {
    method: string;
    path: string;
    want: number;
    timeoutMs: number;
    body?: unknown;
  },
): Promise<{ elapsedMs: number; attempts: number; statuses: number[] }> {
  return page.evaluate(
    async ({ origin, token, method, path, want, timeoutMs, body }) => {
      const start = Date.now();
      let attempts = 0;
      const statuses: number[] = [];
      while (Date.now() - start < timeoutMs) {
        attempts += 1;
        const headers: Record<string, string> = {
          Authorization: `Bearer ${token}`,
        };
        if (body !== undefined) headers["Content-Type"] = "application/json";
        const response = await fetch(`${origin}${path}`, {
          method,
          headers,
          ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
        });
        await response.arrayBuffer().catch(() => undefined);
        if (response.status === want) {
          return { elapsedMs: Date.now() - start, attempts, statuses };
        }
        if (statuses.length < 50) statuses.push(response.status);
      }
      return { elapsedMs: Date.now() - start, attempts, statuses };
    },
    {
      origin: apiOrigin,
      token: await pageIdToken(page),
      method: options.method,
      path: options.path,
      want: options.want,
      timeoutMs: options.timeoutMs,
      body: options.body,
    },
  );
}

test("N08 grant and revocation convergence in live sessions", async ({
  page,
  browser,
}) => {
  expect(process.env.COA_NNI_EXPECT_ROLES_CACHE_TTL ?? "").toBe("0");
  const external = installExternalAudit(page);
  mkdirSync(evidenceDir, { recursive: true });
  const { alpha, beta } = readUiNamespacesManifest();

  // Admin preconditions: no leftover grants, steward data-steward in alpha,
  // analyst data-analyst in beta (for the isolation step).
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
  await signOut(page);

  // ── Steward session (token stays live for the whole convergence run) ────
  await loginThroughKeycloak(page, stewardUser);
  expect(
    await fetchAs(page, { method: "GET", path: `/namespaces/${alpha.id}` }),
  ).toBe(200);
  await page.goto("/profile");
  await expect(
    page.getByRole("rowheader", { name: "data-steward" }),
  ).toBeVisible();
  await shot(page, "n08-baseline-profile");

  // A parallel admin session performs the grant writes.
  const adminCtx = await browser.newContext();
  const adminPage = await adminCtx.newPage();
  await loginThroughKeycloak(adminPage, adminUser);

  // Grant addition converges within the same steward session.
  const grantAddStart = Date.now();
  expect(
    await fetchAs(adminPage, {
      method: "POST",
      path: `/namespaces/${alpha.id}/grants`,
      body: {
        principalType: "User",
        principalId: stewardEmail,
        role: "data-analyst",
      },
    }),
  ).toBe(201);
  const grantAddWriteMs = Date.now() - grantAddStart;
  const grantAdd = await pollStatus(page, {
    method: "GET",
    path: `/namespaces/${alpha.id}`,
    want: 200,
    timeoutMs: 20_000,
  });
  // The PrincipalIndex GSI is eventually consistent, so a pre-convergence
  // read may still be denied; what must hold is a short bounded window with
  // no server error on the way.
  expect(grantAdd.statuses.filter((s) => s >= 500)).toEqual([]);
  expect(grantAdd.elapsedMs).toBeLessThan(5_000);

  // Revoking one of two grants keeps the other authorizing: alpha detail
  // stays 200 on repeated immediate reads, and the Profile row changes
  // without any re-login.
  const stewardGrants = await listGrantsAs(adminPage, alpha.id);
  const stewardGrantRows = (stewardGrants.grants ?? []).filter(
    (g) => g.principalId === stewardEmail,
  );
  expect(stewardGrantRows.map((g) => g.role).sort()).toEqual([
    "data-analyst",
    "data-steward",
  ]);
  const stewardGrantByRole = (role: string) =>
    stewardGrantRows.find((g) => g.role === role)!.grantId!;
  expect(
    await fetchAs(adminPage, {
      method: "DELETE",
      path: `/namespaces/${alpha.id}/grants/${stewardGrantByRole("data-steward")}`,
    }),
  ).toBe(200);
  for (let i = 0; i < 3; i += 1) {
    expect(
      await fetchAs(page, { method: "GET", path: `/namespaces/${alpha.id}` }),
    ).toBe(200);
  }
  await page.goto("/profile");
  await expect(
    page.getByRole("rowheader", { name: "data-analyst" }),
  ).toBeVisible();
  await expect(
    page.getByRole("rowheader", { name: "data-steward" }),
  ).toHaveCount(0);
  await shot(page, "n08-retention-profile");

  // Revoking the unique remaining grant denies the same session without any
  // re-login; the poll records the observed stale sequence and window.
  const revokeStart = Date.now();
  expect(
    await fetchAs(adminPage, {
      method: "DELETE",
      path: `/namespaces/${alpha.id}/grants/${stewardGrantByRole("data-analyst")}`,
    }),
  ).toBe(200);
  const revokeWriteMs = Date.now() - revokeStart;
  const revoke = await pollStatus(page, {
    method: "GET",
    path: `/namespaces/${alpha.id}`,
    want: 403,
    timeoutMs: 20_000,
  });
  // The same bounded-convergence contract: pre-convergence reads may still
  // see the revoked grant (recorded in statuses), never a server error, and
  // never a window that outlasts the entry's cache TTL by an order of
  // magnitude (ROLES_CACHE_TTL_SECONDS=0 makes the residual lag pure GSI).
  expect(revoke.statuses.filter((s) => s >= 500)).toEqual([]);
  expect(revoke.elapsedMs).toBeLessThan(5_000);
  await page.goto("/namespaces");
  await expect(
    page.getByRole("heading", { name: /^namespaces/i }),
  ).toBeVisible();
  await page.getByRole("button", { name: /namespace switcher/i }).click();
  await expect(
    page.getByRole("menuitem", { name: alpha.displayName }),
  ).toHaveCount(0);
  await page.keyboard.press("Escape");
  await page.goto("/profile");
  await expect(page.getByText(/no roles assigned/i)).toBeVisible();
  expect(
    await fetchAs(page, {
      method: "POST",
      path: "/namespaces",
      body: { name: "nni-steward-probe", language: "en" },
    }),
  ).toBe(403);
  await shot(page, "n08-revoked-profile");

  // Account-switch isolation: the analyst's independent beta grant is
  // untouched by the steward's revocation.
  await signOut(page);
  await loginThroughKeycloak(page, outsiderUser);
  expect(
    await fetchAs(page, { method: "GET", path: `/namespaces/${beta.id}` }),
  ).toBe(200);
  expect(
    await fetchAs(page, { method: "GET", path: `/namespaces/${alpha.id}` }),
  ).toBe(403);
  await page.goto("/profile");
  await expect(
    page.getByRole("rowheader", { name: "data-analyst" }),
  ).toBeVisible();
  await shot(page, "n08-outsider-profile");
  await signOut(page);

  // The steward's re-login sees the same denial — no stale resurrection.
  await loginThroughKeycloak(page, stewardUser);
  expect(
    await fetchAs(page, { method: "GET", path: `/namespaces/${alpha.id}` }),
  ).toBe(403);
  await page.goto("/profile");
  await expect(page.getByText(/no roles assigned/i)).toBeVisible();

  writeFileSync(
    convergencePath,
    JSON.stringify(
      {
        rolesCacheTtl: process.env.COA_NNI_EXPECT_ROLES_CACHE_TTL,
        alpha: alpha.id,
        grantAdd: { writeMs: grantAddWriteMs, ...grantAdd },
        otherGrantSourceRetained: true,
        revoke: { writeMs: revokeWriteMs, ...revoke },
        postRevocationBusinessWrite: 403,
        apiOrigin,
        recordedBy: adminEmail,
      },
      null,
      2,
    ),
  );
  await adminCtx.close();
  expect(external.external).toEqual([]);
});
