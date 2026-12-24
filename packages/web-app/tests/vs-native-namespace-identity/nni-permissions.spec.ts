// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * N05–N07 — native Permissions acceptance on the UI-created namespaces
 * (task 4.2).
 *
 * The admin grants different domain roles in the two namespaces created by
 * N03 (Data Steward in alpha, Data Analyst in beta) through the unmodified
 * native Permissions page, views members and roles, and hits the native
 * duplicate refusal. The two domain members and a never-granted user then
 * sign in for real: their Profile, namespace switcher, and namespace detail
 * reflect exactly their own grants; cross-domain reads, unauthorized
 * grant/revoke calls, and unauthorized business writes are denied by the
 * native authorizer without any write. Finally the admin revokes the beta
 * grant through the Permissions UI and the analyst's real login proves the
 * loss while the steward's alpha grant stands.
 */
import { mkdirSync, writeFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import {
  adminEmail,
  apiOrigin,
  adminUser,
  fetchAs,
  installApiAudit,
  installExternalAudit,
  liveEnabled,
  listGrantsAs,
  loginThroughKeycloak,
  nobodyEmail,
  nobodyUser,
  outsiderEmail,
  outsiderUser,
  pageIdToken,
  readUiNamespacesManifest,
  signOut,
  stewardEmail,
  stewardUser,
  sweepDomainGrants,
  type UiNamespaceRef,
} from "./helpers";

test.skip(
  !liveEnabled,
  "COA_NNI_TEST_PASSWORD is required for live browser acceptance",
);

const evidenceDir =
  process.env.COA_NNI_EVIDENCE_DIR ??
  `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/browser`;
const grantsEvidencePath = `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/ui-domain-grants.json`;

async function shot(page: Page, name: string): Promise<void> {
  await page.screenshot({ path: `${evidenceDir}/${name}.png`, fullPage: true });
}

function escapeRe(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Grant one domain role through the native Permissions page modal. */
async function grantViaUi(
  page: Page,
  api: { exchanges: { path: string; method: string; status: number }[] },
  ns: UiNamespaceRef,
  options: { email: string; roleLabel: RegExp; shotName?: string },
): Promise<void> {
  const grantPath = `/namespaces/${ns.id}/grants`;
  const postsBefore = api.exchanges.filter(
    (e) => e.path === grantPath && e.method === "POST",
  ).length;

  await page.goto(`/namespaces/${ns.id}/permissions`);
  await page.getByRole("button", { name: /grant access/i }).click();
  const modal = page.getByLabel(/grant access/i);
  await expect(modal).toBeVisible();
  await modal.getByLabel(/email/i).fill(options.email);
  await modal.getByRole("button", { name: /select a role/i }).click();
  await page.getByRole("option", { name: options.roleLabel }).click();
  if (options.shotName) await shot(page, options.shotName);

  await modal.getByRole("button", { name: /^grant$/i }).click();
  await expect
    .poll(
      () =>
        api.exchanges.filter((e) => e.path === grantPath && e.method === "POST")
          .length,
      { timeout: 15_000 },
    )
    .toBeGreaterThan(postsBefore);
  const post = api.exchanges
    .filter((e) => e.path === grantPath && e.method === "POST")
    .at(-1)!;
  expect(post.status).toBe(201);
  await expect(modal).toBeHidden({ timeout: 15_000 });
}

const DOMAIN_ROLE_HEADERS = [
  "Namespace Owner",
  "Namespace Maintainer",
  "Data Steward",
  "Data Analyst",
];

test("N05 native Permissions grants and views domain roles in both namespaces", async ({
  page,
}) => {
  const api = installApiAudit(page);
  const external = installExternalAudit(page);
  mkdirSync(evidenceDir, { recursive: true });
  const { alpha, beta } = readUiNamespacesManifest();

  await loginThroughKeycloak(page, adminUser);

  // Start clean: drop every leftover steward/outsider grant from earlier runs
  // through the entry API with the page session's own ID token.
  await sweepDomainGrants(page, [stewardEmail, outsiderEmail]);

  // Roles tab: exactly the four native domain roles, NAMESPACE scope, built-in.
  await page.goto(`/namespaces/${alpha.id}/permissions`);
  await expect(
    page.getByRole("heading", { name: /— permissions/i }),
  ).toBeVisible();
  await page.getByRole("tab", { name: /^roles/i }).click();
  for (const role of DOMAIN_ROLE_HEADERS) {
    await expect(page.getByRole("rowheader", { name: role })).toBeVisible();
  }
  await expect(page.getByText(/^NAMESPACE$/).first()).toBeVisible();
  await shot(page, "n05-alpha-roles");

  // Grant Data Steward in alpha and Data Analyst in beta through the native
  // modal; each lands as a 201 and a member row with the granted-by admin.
  await grantViaUi(page, api, alpha, {
    email: stewardEmail,
    roleLabel: /data steward/i,
    shotName: "n05-alpha-grant-form",
  });
  const alphaMembers = page.getByRole("table", { name: /namespace members/i });
  await expect(
    alphaMembers.getByRole("rowheader", { name: stewardEmail }),
  ).toBeVisible();
  await expect(alphaMembers.getByText(/data steward/i).first()).toBeVisible();
  await expect(alphaMembers.getByText(adminEmail).first()).toBeVisible();
  await shot(page, "n05-alpha-member");

  await grantViaUi(page, api, beta, {
    email: outsiderEmail,
    roleLabel: /data analyst/i,
    shotName: "n05-beta-grant-form",
  });
  const betaMembers = page.getByRole("table", { name: /namespace members/i });
  await expect(
    betaMembers.getByRole("rowheader", { name: outsiderEmail }),
  ).toBeVisible();
  await expect(betaMembers.getByText(/data analyst/i).first()).toBeVisible();
  await shot(page, "n05-beta-member");

  // Duplicate grant refusal: the same principal+role again on alpha is
  // rejected by the service (409) and the modal surfaces the native sentence
  // and stays open. (Navigate back — the previous grant left the page on
  // beta's permissions screen.)
  await page.goto(`/namespaces/${alpha.id}/permissions`);
  await page.getByRole("button", { name: /grant access/i }).click();
  const dupModal = page.getByLabel(/grant access/i);
  await expect(dupModal).toBeVisible();
  await dupModal.getByLabel(/email/i).fill(stewardEmail);
  await dupModal.getByRole("button", { name: /select a role/i }).click();
  await page.getByRole("option", { name: /data steward/i }).click();
  await dupModal.getByRole("button", { name: /^grant$/i }).click();
  await expect
    .poll(
      () =>
        api.exchanges
          .filter(
            (e) =>
              e.path === `/namespaces/${alpha.id}/grants` &&
              e.method === "POST",
          )
          .at(-1)!.status,
      { timeout: 15_000 },
    )
    .toBe(409);
  await expect(dupModal.getByText(/already exists/i).first()).toBeVisible();
  await shot(page, "n05-duplicate-refused");
  await dupModal.getByRole("button", { name: /cancel/i }).click();
  await expect(dupModal).toBeHidden();

  expect(external.external).toEqual([]);
});

test("N06 domain members and a never-granted user read by real identity", async ({
  page,
}) => {
  const api = installApiAudit(page);
  const external = installExternalAudit(page);
  mkdirSync(evidenceDir, { recursive: true });
  const { alpha, beta } = readUiNamespacesManifest();

  // Preconditions as admin through the entry API (idempotent when N05 ran):
  // no stale grants anywhere, then steward holds data-steward in alpha and
  // analyst holds data-analyst in beta.
  await loginThroughKeycloak(page, adminUser);
  await sweepDomainGrants(page, [stewardEmail, outsiderEmail]);
  const ensured = await page.evaluate(
    async ({ origin, token, alphaId, betaId, stewardEmail, outsiderEmail }) => {
      const headers = {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      };
      const ensure = async (nsId: string, email: string, role: string) => {
        const list = await fetch(`${origin}/namespaces/${nsId}/grants`, {
          headers,
        });
        if (!list.ok) return `list-${list.status}`;
        const body = (await list.json()) as {
          grants?: { principalId?: string; role?: string }[];
        };
        if (
          (body.grants ?? []).some(
            (g) => g.principalId === email && g.role === role,
          )
        )
          return "ok";
        const created = await fetch(`${origin}/namespaces/${nsId}/grants`, {
          method: "POST",
          headers,
          body: JSON.stringify({
            principalType: "User",
            principalId: email,
            role,
          }),
        });
        return created.status === 201 || created.status === 409
          ? "ok"
          : `grant-${created.status}`;
      };
      return (
        (await ensure(alphaId, stewardEmail, "data-steward")) &&
        (await ensure(betaId, outsiderEmail, "data-analyst"))
      );
    },
    {
      origin: apiOrigin,
      token: await pageIdToken(page),
      alphaId: alpha.id,
      betaId: beta.id,
      stewardEmail,
      outsiderEmail,
    },
  );
  expect(ensured).toBe("ok");
  await signOut(page);

  // ── Data Steward (alpha) ────────────────────────────────────────────────
  await loginThroughKeycloak(page, stewardUser);

  // Namespace switcher: exactly the granted namespace.
  await page.getByRole("button", { name: /namespace switcher/i }).click();
  await expect(
    page.getByRole("menuitem", { name: alpha.displayName }),
  ).toBeVisible();
  await expect(
    page.getByRole("menuitem", { name: beta.displayName }),
  ).toHaveCount(0);
  await page.keyboard.press("Escape");
  await shot(page, "n06-steward-switcher");

  // Profile: the domain row only — no platform role, no other namespace.
  await page.goto("/profile");
  const stewardRoles = page.getByRole("table", { name: /your roles/i });
  await expect(stewardRoles).toBeVisible();
  await expect(
    stewardRoles.getByRole("rowheader", { name: "data-steward" }),
  ).toBeVisible();
  await expect(stewardRoles.getByText(alpha.id)).toBeVisible();
  await expect(
    stewardRoles.getByRole("rowheader", { name: "platform-admin" }),
  ).toHaveCount(0);
  await expect(stewardRoles.getByText(beta.id)).toHaveCount(0);
  await shot(page, "n06-steward-profile");

  // Granted namespace detail reads; the other namespace's detail is denied.
  await page.goto(`/namespaces/${alpha.id}`);
  await expect(
    page.getByRole("heading", { name: escapeRe(alpha.displayName) }),
  ).toBeVisible();
  expect(
    api.exchanges.find((e) => e.path === `/namespaces/${alpha.id}`)!.status,
  ).toBe(200);
  await page.goto(`/namespaces/${beta.id}`);
  await expect(
    page.getByRole("heading", { name: escapeRe(beta.displayName) }),
  ).toHaveCount(0);
  await shot(page, "n06-steward-beta-denied");

  // Permissions page is readable (viewNamespace) but offers no grant/revoke
  // entry to a data-steward.
  await page.goto(`/namespaces/${alpha.id}/permissions`);
  const stewardMembers = page.getByRole("table", {
    name: /namespace members/i,
  });
  await expect(
    stewardMembers.getByRole("rowheader", { name: stewardEmail }),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: /grant access/i })).toHaveCount(
    0,
  );

  // Unauthorized grant, revoke, and cross-domain writes: the native
  // authorizer refuses each, and nothing is written.
  const stewardGrants = await listGrantsAs(page, alpha.id);
  const ownGrantId = (stewardGrants.grants ?? []).find(
    (g) => g.principalId === stewardEmail,
  )?.grantId;
  expect(ownGrantId).toBeTruthy();
  expect(
    await fetchAs(page, {
      method: "POST",
      path: `/namespaces/${alpha.id}/grants`,
      body: {
        principalType: "User",
        principalId: outsiderEmail,
        role: "namespace-owner",
      },
    }),
  ).toBe(403);
  expect(
    await fetchAs(page, {
      method: "DELETE",
      path: `/namespaces/${alpha.id}/grants/${ownGrantId}`,
    }),
  ).toBe(403);
  expect(
    await fetchAs(page, {
      method: "POST",
      path: `/namespaces/${beta.id}/grants`,
      body: {
        principalType: "User",
        principalId: nobodyEmail,
        role: "data-steward",
      },
    }),
  ).toBe(403);
  expect(
    await fetchAs(page, {
      method: "POST",
      path: "/namespaces",
      body: { name: "nni-steward-probe", language: "en" },
    }),
  ).toBe(403);
  expect(await fetchAs(page, { method: "GET", path: "/grants" })).toBe(403);
  const afterRefusals = await listGrantsAs(page, alpha.id);
  expect(
    (afterRefusals.grants ?? []).find((g) => g.principalId === stewardEmail)
      ?.grantId,
  ).toBe(ownGrantId);
  await shot(page, "n06-steward-refusals");
  await signOut(page);

  // ── Data Analyst (beta) ─────────────────────────────────────────────────
  await loginThroughKeycloak(page, outsiderUser);
  await page.getByRole("button", { name: /namespace switcher/i }).click();
  await expect(
    page.getByRole("menuitem", { name: beta.displayName }),
  ).toBeVisible();
  await expect(
    page.getByRole("menuitem", { name: alpha.displayName }),
  ).toHaveCount(0);
  await page.keyboard.press("Escape");

  await page.goto("/profile");
  const analystRoles = page.getByRole("table", { name: /your roles/i });
  await expect(
    analystRoles.getByRole("rowheader", { name: "data-analyst" }),
  ).toBeVisible();
  await expect(analystRoles.getByText(beta.id)).toBeVisible();
  await expect(analystRoles.getByText(alpha.id)).toHaveCount(0);
  await shot(page, "n06-analyst-profile");

  await page.goto(`/namespaces/${beta.id}`);
  await expect(
    page.getByRole("heading", { name: escapeRe(beta.displayName) }),
  ).toBeVisible();
  await page.goto(`/namespaces/${alpha.id}`);
  await expect(
    page.getByRole("heading", { name: escapeRe(alpha.displayName) }),
  ).toHaveCount(0);

  // An analyst may read members in its own namespace but may not grant, and
  // cross-domain reads and business writes are refused.
  expect(
    await fetchAs(page, {
      method: "POST",
      path: `/namespaces/${beta.id}/grants`,
      body: {
        principalType: "User",
        principalId: nobodyEmail,
        role: "data-analyst",
      },
    }),
  ).toBe(403);
  expect(
    await fetchAs(page, {
      method: "POST",
      path: "/namespaces",
      body: { name: "nni-analyst-probe", language: "en" },
    }),
  ).toBe(403);
  expect(
    await fetchAs(page, {
      method: "GET",
      path: `/namespaces/${alpha.id}/grants`,
    }),
  ).toBe(403);
  expect(await fetchAs(page, { method: "GET", path: "/grants" })).toBe(403);
  await shot(page, "n06-analyst-refusals");
  await signOut(page);

  // ── Never-granted user ──────────────────────────────────────────────────
  await loginThroughKeycloak(page, nobodyUser);
  await page.goto("/namespaces");
  await expect(
    page.getByRole("heading", { name: /^namespaces/i }),
  ).toBeVisible();
  await expect(page.getByText(alpha.displayName)).toHaveCount(0);
  await page.goto("/profile");
  const nobodyRoles = page.getByRole("table", { name: /your roles/i });
  await expect(nobodyRoles).toBeVisible();
  await expect(nobodyRoles.getByText(/no roles assigned/i)).toBeVisible();
  await shot(page, "n06-nobody-profile");
  expect(
    await fetchAs(page, { method: "GET", path: `/namespaces/${alpha.id}` }),
  ).toBe(403);
  expect(
    await fetchAs(page, {
      method: "POST",
      path: "/namespaces",
      body: { name: "nni-nobody-probe", language: "en" },
    }),
  ).toBe(403);
  expect(
    await fetchAs(page, {
      method: "POST",
      path: `/namespaces/${alpha.id}/grants`,
      body: {
        principalType: "User",
        principalId: nobodyEmail,
        role: "namespace-owner",
      },
    }),
  ).toBe(403);
  await page.goto(`/namespaces/${alpha.id}`);
  await expect(
    page.getByRole("heading", { name: escapeRe(alpha.displayName) }),
  ).toHaveCount(0);
  await shot(page, "n06-nobody-detail-denied");

  expect(external.external).toEqual([]);
});

test("N07 native Permissions revoke removes domain access; other grants stand", async ({
  page,
}) => {
  const api = installApiAudit(page);
  const external = installExternalAudit(page);
  mkdirSync(evidenceDir, { recursive: true });
  const { alpha, beta } = readUiNamespacesManifest();

  await loginThroughKeycloak(page, adminUser);

  // Idempotent preconditions: the steward grant stands in alpha (checked at
  // the end) and the analyst grant exists in beta to revoke.
  const ensured = await page.evaluate(
    async ({ origin, token, alphaId, stewardEmail, betaId, outsiderEmail }) => {
      const headers = {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      };
      const ensure = async (nsId: string, email: string, role: string) => {
        const list = await fetch(`${origin}/namespaces/${nsId}/grants`, {
          headers,
        });
        if (!list.ok) return `list-${list.status}`;
        const body = (await list.json()) as {
          grants?: { principalId?: string; role?: string }[];
        };
        if (
          (body.grants ?? []).some(
            (g) => g.principalId === email && g.role === role,
          )
        )
          return "ok";
        const created = await fetch(`${origin}/namespaces/${nsId}/grants`, {
          method: "POST",
          headers,
          body: JSON.stringify({
            principalType: "User",
            principalId: email,
            role,
          }),
        });
        return created.status === 201 || created.status === 409
          ? "ok"
          : `grant-${created.status}`;
      };
      for (const target of [
        { nsId: alphaId, email: stewardEmail, role: "data-steward" },
        { nsId: betaId, email: outsiderEmail, role: "data-analyst" },
      ]) {
        const outcome = await ensure(target.nsId, target.email, target.role);
        if (outcome !== "ok") return outcome;
      }
      return "ok";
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
  expect(ensured).toBe("ok");

  // Revoke through the native Permissions UI.
  await page.goto(`/namespaces/${beta.id}/permissions`);
  const betaMembers = page.getByRole("table", { name: /namespace members/i });
  await expect(
    betaMembers.getByRole("rowheader", { name: outsiderEmail }),
  ).toBeVisible();
  await betaMembers
    .getByRole("row", { name: new RegExp(escapeRe(outsiderEmail), "i") })
    .getByRole("checkbox")
    .check();
  await page.getByRole("button", { name: /^revoke$/i }).click();
  const confirm = page.getByLabel(/confirm revoke/i);
  await expect(confirm).toBeVisible();
  await confirm.getByRole("button", { name: /revoke/i }).click();
  await expect(confirm).toBeHidden({ timeout: 15_000 });
  await expect
    .poll(
      () =>
        api.exchanges.some(
          (e) =>
            e.method === "DELETE" &&
            e.path.startsWith(`/namespaces/${beta.id}/grants/`) &&
            e.status === 200,
        ),
      { timeout: 15_000 },
    )
    .toBe(true);
  await page.getByRole("button", { name: /refresh/i }).click();
  await expect(
    betaMembers.getByRole("rowheader", { name: outsiderEmail }),
  ).toBeHidden({ timeout: 15_000 });
  await shot(page, "n07-beta-revoked");

  // The analyst's real login loses the namespace everywhere.
  await signOut(page);
  await loginThroughKeycloak(page, outsiderUser);
  await page.goto("/namespaces");
  await expect(
    page.getByRole("heading", { name: /^namespaces/i }),
  ).toBeVisible();
  await expect(page.getByText(beta.displayName)).toHaveCount(0);
  await page.goto("/profile");
  const analystRoles = page.getByRole("table", { name: /your roles/i });
  await expect(analystRoles).toBeVisible();
  await expect(analystRoles.getByText(/no roles assigned/i)).toBeVisible();
  expect(
    await fetchAs(page, { method: "GET", path: `/namespaces/${beta.id}` }),
  ).toBe(403);
  await shot(page, "n07-analyst-after-revoke");
  await signOut(page);

  // Back as admin: the steward's independent alpha grant still stands, and
  // the platform role still spans both namespaces.
  await loginThroughKeycloak(page, adminUser);
  await page.goto(`/namespaces/${alpha.id}/permissions`);
  const alphaMembers = page.getByRole("table", { name: /namespace members/i });
  await expect(
    alphaMembers.getByRole("rowheader", { name: stewardEmail }),
  ).toBeVisible();
  await page.goto(`/namespaces/${beta.id}/permissions`);
  await expect(
    page.getByRole("table", { name: /namespace members/i }),
  ).toBeVisible();
  await shot(page, "n07-admin-alpha-retained");

  writeFileSync(
    grantsEvidencePath,
    JSON.stringify(
      {
        alpha: {
          id: alpha.id,
          name: alpha.name,
          domainGrant: { principal: stewardEmail, role: "data-steward" },
        },
        beta: {
          id: beta.id,
          name: beta.name,
          domainGrant: {
            principal: outsiderEmail,
            role: "data-analyst",
            revoked: true,
          },
        },
        apiOrigin,
      },
      null,
      2,
    ),
  );

  expect(external.external).toEqual([]);
});
