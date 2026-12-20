// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * P02-P04: cross-page review, account switch and revocation-first-read on the
 * native console (tasks 5.5, 6.2-6.5).
 *
 * - P02 walks every page of the caller's grants and namespaces with the
 *   design §6 fixture (`maxResults=1` injected by route rewriting) and checks
 *   multi's two-domain field-visibility contrast on the real API responses.
 * - P03 switches from an entitled account to frank and verifies the empty
 *   profile without any stale content from the previous session.
 * - P04 restores bob's two independent sources, revokes them one at a time in
 *   an independent process and confirms the write before refreshing: the first
 *   read drops the revoked source while the other survives. No waiting,
 *   polling, re-login or cache clearing.
 */

import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { installNetworkAudit, installProfilePageSizeOne, installResponseAudit, loginThroughKeycloak, signOut } from "./helpers";

const password = process.env.COA_CONSOLE_PASSWORD ?? "";
const retailUuid = "11111111-1111-4111-8111-111111111111";

function coaAuth(args: string[]): void {
  execFileSync("uv", ["run", "coa-auth", ...args], {
    cwd: process.env.COA_REPO_ROOT ?? "../../../..",
    env: {
      ...process.env,
      COA_AUTH_ENDPOINT: process.env.COA_AUTH_ENDPOINT ?? "http://127.0.0.1:18080",
      COA_AUTH_ENDPOINT_PORT: "18080",
      COA_AUTH_ROLES_TABLE: process.env.COA_AUTH_ROLES_TABLE ?? "coa-poc-roles",
      COA_AUTH_RRM_TABLE: process.env.COA_AUTH_RRM_TABLE ?? "coa-poc-resource-role-mappings",
      COA_AUTH_ACCESS_KEY_ID: process.env.COA_AUTH_ACCESS_KEY_ID ?? "AKIAIOSFODNN7EXAMPLE",
      COA_AUTH_SECRET_ACCESS_KEY:
        process.env.COA_AUTH_SECRET_ACCESS_KEY ?? "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    },
    stdio: "pipe",
  });
}

function grant(principalType: string, principalId: string, role: string): void {
  coaAuth([
    "grant",
    "--principal-type",
    principalType,
    "--principal-id",
    principalId,
    "--resource-type",
    "Namespace",
    "--resource-id",
    retailUuid,
    "--role",
    role,
  ]);
}

function revoke(principalType: string, principalId: string, role: string): void {
  coaAuth([
    "revoke",
    "--principal-type",
    principalType,
    "--principal-id",
    principalId,
    "--resource-type",
    "Namespace",
    "--resource-id",
    retailUuid,
    "--role",
    role,
  ]);
}

test.describe("P02 cross-page review with page size one", () => {
  test.skip(() => password === "", "set COA_CONSOLE_PASSWORD to run");

  test("multi sees both domains and the field-visibility contrast", async ({ page }) => {
    installProfilePageSizeOne(page);
    const audit = installNetworkAudit(page);
    const responses = installResponseAudit(page);
    // Field visibility is an API-contract property (the grants table shows
    // provenance, not physical schema), so the contrast is asserted on the
    // real responses the page received.
    const grantsBodies: { grants: Record<string, unknown>[] }[] = [];
    page.on("response", async (response) => {
      if (new URL(response.url()).pathname === "/local-api/principals/me/grants") {
        try {
          grantsBodies.push((await response.json()) as { grants: Record<string, unknown>[] });
        } catch {
          // A torn-down page may abandon a body; the next page's is used.
        }
      }
    });

    await loginThroughKeycloak(page, "multi", password);
    await expect(page).toHaveURL(/\/profile$/);
    await expect(page.getByText("namespace-maintainer").first()).toBeVisible();

    // Both domains' grants arrive across the page walk (page size 1).
    const merged = grantsBodies.flatMap((body) => body.grants ?? []);
    const byResource = new Map(merged.map((grant) => [grant["namespaceId"], grant]));
    const retail = byResource.get("11111111-1111-4111-8111-111111111111");
    const logistics = byResource.get("22222222-2222-4222-8222-222222222222");
    expect(retail).toBeDefined();
    expect(logistics).toBeDefined();
    // Retail: maintainer holds viewSource — both override fields survive.
    expect(retail?.["tableAllowlist"]).toEqual(["retail_orders", "retail_orders_aux"]);
    expect(retail?.["columnDenylist"]).toEqual({ retail_orders: ["internal_cost"] });
    // Logistics: analyst is schema-blind — the grant stays, the schema is withheld.
    expect(logistics?.["role"]).toBe("data-analyst");
    expect(logistics?.["tableAllowlist"]).toBeUndefined();
    expect(logistics?.["columnDenylist"]).toBeUndefined();
    // Grant ids are stable and unique across the walk.
    const ids = merged.map((grant) => grant["grantId"]);
    expect(new Set(ids).size).toBe(ids.length);

    // Both ACTIVE spaces appear by display name.
    await page.getByRole("tab", { name: /namespaces/i }).click();
    await expect(page.getByText("Retail Sales")).toBeVisible();
    await expect(page.getByText("Logistics")).toBeVisible();

    // The audit shows the paged walk: more than one grants page under the
    // injected page size, each correlation id minted by the server.
    const grantsCalls = audit.localApi.filter((entry) =>
      entry.path.startsWith("/local-api/principals/me/grants"),
    );
    expect(grantsCalls.length).toBeGreaterThanOrEqual(2);
    // The fixture injected the page size into every unpaged request; the
    // response URL is authoritative because the request event shows the
    // pre-rewrite URL when a route rewrites it.
    const grantExchanges = responses.exchanges.filter((entry) => entry.path === "/local-api/principals/me/grants");
    expect(grantExchanges.length).toBeGreaterThanOrEqual(2);
    const paged = grantExchanges.filter((entry) => entry.query.includes("maxResults=1"));
    expect(paged.length).toBeGreaterThanOrEqual(1);
    for (const exchange of grantExchanges) {
      expect(exchange.status).toBe(200);
      expect(exchange.requestId).not.toBeNull();
    }
  });
});

test.describe("P03 account switch isolation", () => {
  test.skip(() => password === "", "set COA_CONSOLE_PASSWORD to run");

  test("frank sees an empty profile after an entitled session", async ({ page }) => {
    const audit = installNetworkAudit(page);

    await loginThroughKeycloak(page, "multi", password);
    await expect(page).toHaveURL(/\/profile$/);
    await expect(page.getByText("namespace-maintainer").first()).toBeVisible();

    await signOut(page);
    await loginThroughKeycloak(page, "frank", password);
    await expect(page).toHaveURL(/\/profile$/);
    const userMenu = page.getByRole("button", { name: /user menu/i });
    await expect(userMenu).toContainText("frank@example.com");

    // frank holds no grants: the empty states are the real ones, and nothing
    // from multi's session survived.
    await expect(page.getByText("No roles assigned.")).toBeVisible();
    await expect(page.getByText("namespace-maintainer")).toHaveCount(0);
    await expect(page.getByText("Retail Sales")).toHaveCount(0);
    expect(audit.external).toEqual([]);
  });
});

test.describe("P04 revocation first read", () => {
  test.skip(() => password === "", "set COA_CONSOLE_PASSWORD to run");

  test("revoked source drops on first refresh; independent source survives", async ({ page }) => {
    // Restore both independent sources so the test is idempotent: earlier
    // runs may have revoked them (the re-grant is an idempotent key write).
    grant("Group", "retail-stewards", "data-steward");
    grant("User", "bob", "data-steward");

    const responses = installResponseAudit(page);
    await loginThroughKeycloak(page, "bob", password);
    await expect(page).toHaveURL(/\/profile$/);

    // bob holds the same role through two independent sources (group and
    // direct): both rows render with their own provenance.
    await expect(page.getByText("data-steward")).toHaveCount(2);
    const sources = () => {
      const bodies = responses.exchanges
        .filter((entry) => entry.path === "/local-api/principals/me/grants" && entry.status === 200)
        .map((entry) => entry.body);
      return bodies;
    };
    void sources;

    // Independent-process revocation of the GROUP source with write
    // confirmation, then the very next read happens in the same session by
    // clicking Refresh once. The first read drops the group row and keeps the
    // direct one.
    revoke("Group", "retail-stewards", "data-steward");
    await page.getByRole("button", { name: /refresh/i }).click();
    await expect(page.getByText("data-steward")).toHaveCount(1);
    const afterFirst = (await (
      responses.exchanges.filter((entry) => entry.path === "/local-api/principals/me/grants" && entry.status === 200).at(-1)?.body()
    )) as { grants: { principalType: string; principalId: string }[] } | undefined;
    expect(afterFirst?.grants).toHaveLength(1);
    expect(afterFirst?.grants[0]).toMatchObject({ principalType: "User", principalId: "bob" });

    // Second revocation removes the last source: the profile is truly empty
    // on the first read after the write, with no stale row or detail left.
    revoke("User", "bob", "data-steward");
    await page.getByRole("button", { name: /refresh/i }).click();
    await expect(page.getByText("No roles assigned.")).toBeVisible();
    await expect(page.getByText("data-steward")).toHaveCount(0);
    const afterSecond = (await (
      responses.exchanges.filter((entry) => entry.path === "/local-api/principals/me/grants" && entry.status === 200).at(-1)?.body()
    )) as { grants: unknown[] } | undefined;
    expect(afterSecond?.grants).toEqual([]);
  });
});
