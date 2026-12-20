// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * P01: real login, renewal, reload, sign-out and re-login on the native
 * console (task 4.4). The browser drives the actual authorization-code +
 * PKCE flow against the loopback Keycloak realm through the console's own
 * OIDCProvider; the local API adapter answers the Profile reads. Evidence is
 * the on-page identity plus the sanitized network audit: only the four
 * control-plane operations are called, and never AWS or MCP endpoints.
 */

import { expect, test } from "@playwright/test";
import { installNetworkAudit, loginThroughKeycloak, signOut } from "./helpers";

const username = process.env.COA_CONSOLE_USER ?? "multi";
const password = process.env.COA_CONSOLE_PASSWORD ?? "";
const email = process.env.COA_CONSOLE_EMAIL ?? "multi@example.com";

test.describe("P01 login and identity consistency", () => {
  test.skip(() => password === "", "set COA_CONSOLE_PASSWORD to run");

  test("login, reload, sign out and re-login keep the same identity", async ({ page }) => {
    const audit = installNetworkAudit(page);

    await loginThroughKeycloak(page, username, password);

    // The logged-in root route forwards to /profile in local mode. The top
    // navigation's user menu and the Profile identity card carry the same
    // account; Cloudscape renders duplicate a11y nodes, so assert through the
    // accessible roles instead of raw text search.
    await expect(page).toHaveURL(/\/profile$/);
    const userMenu = page.getByRole("button", { name: /user menu/i });
    await expect(userMenu).toContainText(email);
    await expect(page.getByRole("heading", { name: "Profile", level: 1 })).toBeVisible();
    await expect(page.getByRole("definition").filter({ hasText: email }).first()).toBeVisible();

    // A browser reload keeps the same session and identity.
    await page.reload();
    await expect(page).toHaveURL(/\/profile$/);
    await expect(userMenu).toContainText(email);
    await expect(page.getByRole("definition").filter({ hasText: email }).first()).toBeVisible();

    // Sign out returns to the login page; logging back in restores the same
    // identity on a fresh session.
    await signOut(page);
    await loginThroughKeycloak(page, username, password);
    await expect(page).toHaveURL(/\/profile$/);
    await expect(userMenu).toContainText(email);

    // Only the local control-plane operations were called; nothing reached
    // AWS or MCP infrastructure.
    expect(audit.external).toEqual([]);
    const calledPaths = new Set(audit.localApi.map((entry) => entry.path));
    for (const path of calledPaths) {
      expect(path).toMatch(/^\/local-api\/(principals\/me\/grants|roles|namespaces)/);
    }
  });
});
