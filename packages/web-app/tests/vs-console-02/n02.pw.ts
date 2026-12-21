// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * N02 browser leg: a non-admin reaches the live console and every creation
 * path is closed. The platform viewer sees no create affordance on the list,
 * and the direct /namespaces/create URL ends in the server's 403 — the form
 * shows the access-denied alert and the space is never created. Runs against
 * the real console, the real Keycloak realm and the real adapter (management
 * extension on).
 */

import { expect, test } from "@playwright/test";
import { loginThroughKeycloak, signOut, stubRuntimeConfig } from "./helpers";

const adminPassword = process.env.COA_CONSOLE_PASSWORD ?? "";
const testPassword = process.env.COA_VSAUTH02_TEST_PASSWORD ?? adminPassword;

const uniqueSuffix = Date.now().toString(36).slice(-6);
const attemptedName = `n02-browser-${uniqueSuffix}`;

test.describe("N02 non-admin creation is closed", () => {
  test.skip(() => adminPassword === "", "set COA_CONSOLE_PASSWORD to run");

  test("platform viewer: no create affordance; direct URL is refused by the server", async ({
    page,
  }) => {
    stubRuntimeConfig(page, true);
    await loginThroughKeycloak(page, "eve", testPassword);

    // 1) The list hides every create affordance for a non-admin.
    await page.goto("/namespaces");
    await expect(page.getByRole("heading", { level: 1 })).toContainText(/namespace/i);
    await expect(page.getByText("Create namespace")).toHaveCount(0);

    // 2) The direct create URL still renders the form (the route is public),
    //    but the server refuses the submission with the live 403.
    await page.goto("/namespaces/create");
    await page.getByLabel("Namespace name").fill(attemptedName);
    await page.getByLabel("Owner email").fill("frank@example.com");
    await expect(page.getByLabel("Machine name")).toHaveValue(
      new RegExp(attemptedName.toLowerCase().slice(0, 10)),
    );
    await page.getByRole("button", { name: "Create namespace" }).click();
    await page.getByRole("dialog").waitFor();
    await page.getByRole("button", { name: "Confirm and create" }).click();
    await expect(page.getByText(/access denied/i).first()).toBeVisible();
    // The list never gains the attempted space.
    await page.goto("/namespaces");
    await expect(page.getByRole("link", { name: new RegExp(attemptedName) })).toHaveCount(0);

    await signOut(page);

    // 3) A domain owner is equally refused through the same direct URL.
    stubRuntimeConfig(page, true);
    await loginThroughKeycloak(page, "alice", testPassword);
    await page.goto("/namespaces");
    await expect(page.getByText("Create namespace")).toHaveCount(0);
    await page.goto("/namespaces/create");
    await page.getByLabel("Namespace name").fill(`${attemptedName}-a`);
    await page.getByLabel("Owner email").fill("frank@example.com");
    await page.getByRole("button", { name: "Create namespace" }).click();
    await page.getByRole("dialog").waitFor();
    await page.getByRole("button", { name: "Confirm and create" }).click();
    await expect(page.getByText(/access denied/i).first()).toBeVisible();
  });
});
