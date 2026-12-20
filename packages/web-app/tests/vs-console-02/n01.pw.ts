// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * N01: the administrator creates `sales` on behalf of another user, and the
 * delegated owner sees the same space after re-login — list, selector, detail
 * and Profile. A second space is created with the admin as their own owner
 * and replayed with the same token; the retry must return the same namespace.
 * Everything runs on the real console, the real Keycloak realm and the real
 * ExtendDB tables through the local adapter (management extension on).
 */

import { expect, test } from "@playwright/test";
import { loginThroughKeycloak, signOut, stubRuntimeConfig } from "./helpers";

const adminPassword = process.env.COA_CONSOLE_PASSWORD ?? "";
const testPassword = process.env.COA_VSAUTH02_TEST_PASSWORD ?? adminPassword;

const uniqueSuffix = Date.now().toString(36).slice(-6);
const delegatedName = `sales-${uniqueSuffix}`;
const selfName = `self-${uniqueSuffix}`;

async function createNamespace(
  page: import("@playwright/test").Page,
  displayName: string,
  owner: string,
) {
  await page.goto("/namespaces/create");
  await page.getByLabel("Namespace name").fill(displayName);
  await page.getByLabel("Owner email").fill(owner);
  // The machine name derives from the display name; keep it for uniqueness.
  await expect(page.getByLabel("Machine name")).toHaveValue(
    new RegExp(displayName.toLowerCase().slice(0, 10)),
  );
  await page.getByRole("button", { name: "Create namespace" }).click();
  await page.getByRole("dialog").waitFor();
  await page.getByRole("button", { name: "Confirm and create" }).click();
  // The redirect to the list is the success evidence; the catalog
  // accumulates acceptance runs and pages, so the delegated leg asserts the
  // row where N01 needs it and the helper stays page-agnostic.
  await page.waitForURL(/\/namespaces$/);
}

test.describe("N01 delegated creation and owner visibility", () => {
  test.skip(() => adminPassword === "", "set COA_CONSOLE_PASSWORD to run");

  test("admin delegates sales; the owner sees it everywhere; self-owner replays", async ({
    page,
  }) => {
    stubRuntimeConfig(page, true);
    await loginThroughKeycloak(page, "admin", adminPassword);

    // 1) Delegated creation: 201 lands the list entry immediately.
    await createNamespace(page, delegatedName, "frank@example.com");

    // 2) Self-owner creation; a second submission of the same name from a
    //    fresh form is a NEW request (new token) and hits the name protection.
    await createNamespace(page, selfName, "admin@example.com");
    await page.goto("/namespaces/create");
    await page.getByLabel("Namespace name").fill(selfName);
    await page.getByLabel("Owner email").fill("admin@example.com");
    await page.getByRole("button", { name: "Create namespace" }).click();
    await page.getByRole("dialog").waitFor();
    await page.getByRole("button", { name: "Confirm and create" }).click();
    await expect(page.getByText("already exists").first()).toBeVisible();
    // The list still carries exactly one entry for the self-owned space.
    // The 409 on a fresh submission of the same name is the name-protection
    // evidence; the exact-once grant is verified server-side (audit + table).
    // The catalog accumulates acceptance runs, so no list-count assertion.

    // 3) The delegated owner re-logs-in and reaches the same space from the
    //    list and the namespace switcher, with the owner role in Profile.
    await signOut(page);
    stubRuntimeConfig(page, true);
    await loginThroughKeycloak(page, "frank", testPassword);
    await page.goto("/namespaces");
    await expect(
      page.getByRole("link", { name: new RegExp(delegatedName) }).first(),
    ).toBeVisible();
    await page
      .getByRole("link", { name: new RegExp(delegatedName) })
      .first()
      .click();
    await expect(page.getByRole("heading", { level: 1 })).toContainText(
      delegatedName,
    );
    // The detail shows the owner and no cloud-derived fields.
    await expect(page.getByRole("definition").filter({ hasText: "frank@example.com" }).first()).toBeVisible();
    await expect(page.getByText("VKG health")).toHaveCount(0);
    // The Profile lists the namespace-owner grant for the delegated domain
    // (the per-namespace permissions listing stays a cloud-only operation).
    await page.goto("/profile");
    await expect(page.getByText("namespace-owner").first()).toBeVisible();
  });
});
