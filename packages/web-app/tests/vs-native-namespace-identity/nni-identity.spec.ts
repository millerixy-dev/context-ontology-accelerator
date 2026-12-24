// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * N01/N02 — native web integration and platform Identity acceptance.
 *
 * Task 2.2: the unmodified native console configured through runtime-config.json
 * (authority/clientId/scope/apiEndpoint) signs in against the loopback Keycloak
 * realm with the native ID token; Namespaces, Identity and Profile pages read
 * through the real authorizer.
 *
 * Task 4.1: Identity → Members Grant access / Revoke on platform roles, with
 * the granted account's real login proving the effect and native refusals
 * proving the boundary.
 */
import { expect, test, type Page } from "@playwright/test";
import {
  adminEmail,
  adminUser,
  apiOrigin,
  outsiderEmail,
  installApiAudit,
  installExternalAudit,
  liveEnabled,
  loginThroughKeycloak,
  outsiderUser,
  pageIdToken,
  signOut,
  testPassword,
} from "./helpers";

test.skip(!liveEnabled, "COA_NNI_TEST_PASSWORD is required for live browser acceptance");

const evidenceDir =
  process.env.COA_NNI_EVIDENCE_DIR ??
  `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/browser`;

async function shot(page: Page, name: string): Promise<void> {
  await page.screenshot({ path: `${evidenceDir}/${name}.png`, fullPage: true });
}

test("N01 native web integration: sign-in, Namespaces, Identity, Profile", async ({
  page,
}) => {
  const api = installApiAudit(page);
  const external = installExternalAudit(page);

  await loginThroughKeycloak(page, adminUser);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await shot(page, "n01-home");

  // Namespaces: the native list route reads through the entry's authorizer.
  await page.goto("/namespaces");
  await expect(page.getByRole("heading", { name: /namespaces/i }).first()).toBeVisible();
  await expect
    .poll(() => api.exchanges.some((e) => e.path === "/namespaces" && e.method === "GET"), {
      timeout: 15_000,
    })
    .toBe(true);
  const firstNsList = api.exchanges.find((e) => e.path === "/namespaces" && e.method === "GET")!;
  expect(firstNsList.status).toBe(200);
  await shot(page, "n01-namespaces");

  // Identity: the platform roles catalog carries exactly the two grantable
  // platform roles, and the members table lists the seeded admin grant.
  await page.goto("/identity");
  await expect
    .poll(() => api.exchanges.some((e) => e.path === "/roles"), { timeout: 15_000 })
    .toBe(true);
  const rolesResponse = api.exchanges.find((e) => e.path === "/roles")!;
  expect(rolesResponse.status).toBe(200);
  const rolesBody = (await rolesResponse!.body()) as { roles?: { roleId?: string }[] };
  const roleIds = (rolesBody.roles ?? []).map((r) => r.roleId).sort();
  expect(roleIds).toEqual(["platform-admin", "platform-viewer"]);
  await expect(page.getByRole("tab", { name: /roles/i })).toBeVisible();
  await page.getByRole("tab", { name: /roles/i }).click();
  await expect(page.getByText(/platform admin/i).first()).toBeVisible();
  await expect(page.getByText(/platform viewer/i).first()).toBeVisible();
  const grantsResponse = api.exchanges.find(
    (e) => e.path === "/grants" && e.method === "GET",
  );
  expect(grantsResponse?.status).toBe(200);
  const grantsBody = (await grantsResponse!.body()) as { grants?: { principalId?: string }[] };
  expect(
    (grantsBody.grants ?? []).some(
      (g) => g.principalId === adminEmail,
    ),
  ).toBe(true);
  await page.getByRole("tab", { name: /members/i }).click();
  await expect(page.getByRole("table", { name: /platform members/i })).toBeVisible();
  await expect(page.getByRole("rowheader", { name: adminEmail })).toBeVisible();
  await shot(page, "n01-identity");

  // Profile: the account's own roles — the platform grant and the owned
  // namespaces (raw roleIds, one row per grant).
  await page.goto("/profile");
  const rolesTable = page.getByRole("table", { name: /your roles/i });
  await expect(rolesTable).toBeVisible();
  await expect(rolesTable.getByRole("rowheader", { name: "platform-admin" })).toBeVisible();
  await expect(rolesTable.getByRole("rowheader", { name: "namespace-owner" }).first()).toBeVisible();
  await shot(page, "n01-profile");

  // The whole session stayed on loopback origins.
  expect(external.external).toEqual([]);
});

test("N02 platform role grant, real effect, revoke, and refusals", async ({
  page,
}) => {
  const api = installApiAudit(page);

  // Grant platform-viewer to the outsider through the Identity UI. Any grant
  // left over by an earlier run is revoked first through the entry API with
  // the page session's own ID token, so the flow starts clean regardless of
  // how the members table rendered when the check ran.
  await loginThroughKeycloak(page, adminUser);
  await page.goto("/identity");
  await expect(page.getByRole("table", { name: /platform members/i })).toBeVisible();
  const cleanup = await page.evaluate(async ({ origin, token, email }) => {
    const headers = { Authorization: `Bearer ${token}` };
    const list = await fetch(`${origin}/grants`, { headers });
    if (!list.ok) return `list-${list.status}`;
    const body = (await list.json()) as { grants?: { principalId?: string; grantId?: string }[] };
    const targets = (body.grants ?? []).filter((g) => g.principalId === email && g.grantId);
    for (const grant of targets) {
      const removed = await fetch(`${origin}/grants/${grant.grantId}`, {
        method: "DELETE",
        headers,
      });
      if (!removed.ok) return `delete-${removed.status}`;
    }
    return targets.length === 0 ? "clean" : "revoked";
  }, { origin: apiOrigin, token: await pageIdToken(page), email: outsiderEmail });
  expect(cleanup).toMatch(/clean|revoked/);

  await page.getByRole("button", { name: /grant access/i }).click();
  await expect(page.getByText(/grant platform access/i)).toBeVisible();
  await page.getByLabel(/email/i).fill(outsiderEmail);
  await page.getByRole("button", { name: /platform role select/i }).click();
  await page.getByRole("option", { name: /platform viewer/i }).click();
  await page.getByRole("button", { name: /^grant$/i }).click();
  await expect(page.getByText(/grant platform access/i)).toBeHidden({ timeout: 20_000 });

  await expect
    .poll(() => api.exchanges.some((e) => e.path === "/grants" && e.method === "POST"), {
      timeout: 15_000,
    })
    .toBe(true);
  expect(api.exchanges.find((e) => e.path === "/grants" && e.method === "POST")!.status).toBe(201);
  await expect
    .poll(async () => {
      await page.getByRole("button", { name: /refresh/i }).click();
      const last = api.exchanges
        .filter((e) => e.path === "/grants" && e.method === "GET")
        .at(-1)!;
      const body = (await last.body()) as { grants?: { principalId?: string; role?: string }[] };
      return (body.grants ?? []).some(
        (g) => g.principalId === outsiderEmail && g.role === "platform-viewer",
      );
    }, { timeout: 15_000 })
    .toBe(true);
  await expect(page.getByRole("rowheader", { name: outsiderEmail })).toBeVisible();
  await shot(page, "n02-granted");

  // Native duplicate-grant refusal: granting the same principal+role again is
  // rejected by the service (ConflictError) and the modal shows the sentence.
  await page.getByRole("button", { name: /grant access/i }).click();
  await expect(page.getByText(/grant platform access/i)).toBeVisible();
  await page.getByLabel(/email/i).fill(outsiderEmail);
  await page.getByRole("button", { name: /platform role select/i }).click();
  await page.getByRole("option", { name: /platform viewer/i }).click();
  await page.getByRole("button", { name: /^grant$/i }).click();
  await expect(page.getByText(/already|conflict|exists/i).first()).toBeVisible({ timeout: 20_000 });
  await shot(page, "n02-duplicate-refused");
  await page.getByRole("button", { name: /cancel/i }).click();
  await expect(page.getByText(/grant platform access/i)).toBeHidden();

  // The granted account's real login: platform-viewer reads the members list.
  await signOut(page);
  await loginThroughKeycloak(page, outsiderUser);
  await page.goto("/identity");
  await expect(page.getByRole("table", { name: /platform members/i })).toBeVisible();
  await expect(page.getByRole("rowheader", { name: outsiderEmail })).toBeVisible();
  await expect(page.getByRole("rowheader", { name: adminEmail })).toBeVisible();

  // A viewer may read but not revoke: selecting and revoking is refused by
  // the native authorizer (403) and the UI surfaces the service sentence.
  await page
    .getByRole("row", { name: new RegExp(outsiderEmail.replace(".", "\\."), "i") })
    .getByRole("checkbox")
    .check();
  await page.getByRole("button", { name: /revoke/i }).click();
  await page
    .getByLabel(/confirm revoke/i)
    .getByRole("button", { name: /revoke/i })
    .click();
  await expect(page.getByText(/403|not authorized|denied|failed/i).first()).toBeVisible({
    timeout: 20_000,
  });
  await shot(page, "n02-viewer-revoke-refused");
  // The confirm modal surfaces the error and stays open — dismiss it.
  await page
    .getByLabel(/confirm revoke/i)
    .getByRole("button", { name: /cancel/i })
    .click();
  await expect(page.getByLabel(/confirm revoke/i)).toBeHidden();

  // Back as admin: revoke the viewer grant; the outsider loses read access.
  await signOut(page);
  await loginThroughKeycloak(page, adminUser);
  await page.goto("/identity");
  await page
    .getByRole("row", { name: new RegExp(outsiderEmail.replace(".", "\\."), "i") })
    .getByRole("checkbox")
    .check();
  await page.getByRole("button", { name: /revoke/i }).click();
  await page
    .getByLabel(/confirm revoke/i)
    .getByRole("button", { name: /revoke/i })
    .click();
  // The audit also holds the viewer's denied DELETE (403) from the refusal
  // step, so assert the successful revocation by its 200, not first match.
  await expect
    .poll(
      () =>
        api.exchanges.some(
          (e) => e.method === "DELETE" && e.path.startsWith("/grants/") && e.status === 200,
        ),
      { timeout: 15_000 },
    )
    .toBe(true);
  await expect
    .poll(async () => {
      await page.getByRole("button", { name: /refresh/i }).click();
      const last = api.exchanges
        .filter((e) => e.path === "/grants" && e.method === "GET")
        .at(-1)!;
      const body = (await last.body()) as { grants?: { principalId?: string }[] };
      return (body.grants ?? []).some((g) => g.principalId === outsiderEmail);
    }, { timeout: 15_000 })
    .toBe(false);
  await shot(page, "n02-revoked");

  // A non-platform user cannot grant or read the platform members list:
  // the same account that used the Identity page now gets native refusals.
  await signOut(page);
  await loginThroughKeycloak(page, outsiderUser);
  await page.goto("/identity");
  await expect
    .poll(async () => {
      return page.evaluate(async ({ origin, token }) => {
        const response = await fetch(`${origin}/grants`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        return response.status;
      }, { origin: apiOrigin, token: await pageIdToken(page) });
    }, { timeout: 15_000 })
    .toBe(403);
  await shot(page, "n02-outsider-identity-refused");
});
