// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Smoke coverage for the management extension's UI contract (task 5.1/5.2):
 * the create entry, its machine-name and owner fields, the lifecycle-action
 * hiding and the profile-only redirect. The full N01-N07 business runs live
 * against the prepared environment in the acceptance round.
 */

import { expect, test } from "@playwright/test";
import { loginThroughKeycloak, stubRuntimeConfig } from "./helpers";

const username = process.env.COA_CONSOLE_USER ?? "admin";
const password = process.env.COA_CONSOLE_PASSWORD ?? "";

test.describe("VS-CONSOLE-02 management UI contract", () => {
  test.skip(() => password === "", "set COA_CONSOLE_PASSWORD to run");

  test("management mode: create entry with machine name and owner; no lifecycle actions", async ({
    page,
  }) => {
    stubRuntimeConfig(page, true);
    await loginThroughKeycloak(page, username, password);

    // The list carries no status/delete affordances in local mode, but the
    // platform admin sees the create entry.
    await page.goto("/namespaces");
    await expect(page).toHaveURL(/\/namespaces$/);
    await expect(page.getByRole("button", { name: "Create namespace" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Change status" })).toHaveCount(0);

    // The create form offers the machine name and owner email fields.
    await page.goto("/namespaces/create");
    await expect(page.getByLabel("Machine name")).toBeVisible();
    await expect(page.getByLabel("Owner email")).toBeVisible();
    await expect(page.getByText("Confirm namespace language")).toBeHidden();
  });

  test("profile-only mode: the create entry redirects to the list", async ({
    page,
  }) => {
    stubRuntimeConfig(page, false);
    await loginThroughKeycloak(page, username, password);

    await page.goto("/namespaces/create");
    await expect(page).toHaveURL(/\/namespaces$/);
    await expect(page.getByRole("button", { name: "Create namespace" })).toHaveCount(0);
  });
});
