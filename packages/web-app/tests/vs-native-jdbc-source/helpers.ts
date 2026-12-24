// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Shared helpers for the vs-jdbc-source-local browser acceptance.
 *
 * Every script drives the unmodified native console (default vite config, no
 * localProfile) against the loopback Keycloak realm and the
 * ApiGatewayEventAdapter entry (:8337) with control-plane and sources route
 * groups enabled. Passwords come from the environment only
 * (COA_NNI_TEST_PASSWORD); nothing sensitive lives in the repo or the test
 * process logs.
 */
import { expect, type Page } from "@playwright/test";

export const adminUser = process.env.COA_VSJDBC_ADMIN_USER ?? "nni-admin";
export const adminEmail = `${adminUser}@example.com`;
export const testPassword = process.env.COA_NNI_TEST_PASSWORD ?? "";

/** The native console is live only when a fixture password is supplied. */
export const liveEnabled = testPassword !== "";

/** The entry's API origin: where the generated client sends sources calls. */
export const apiOrigin = process.env.COA_VSJDBC_API_ORIGIN ?? "http://127.0.0.1:8337";

export async function pageIdToken(page: Page): Promise<string> {
  return page.evaluate(() => {
    let idToken = "";
    for (const store of [window.sessionStorage, window.localStorage]) {
      for (const key of Object.keys(store)) {
        try {
          const user = JSON.parse(store.getItem(key) ?? "null");
          if (user && typeof user.id_token === "string")
            idToken = user.id_token;
        } catch {
          // ignore non-OIDC keys
        }
      }
    }
    return idToken;
  });
}

/**
 * Complete the real Keycloak login form from the native console's login page.
 * The native app's callback lands on /authenticate/ then replaces to "/".
 */
export async function loginThroughKeycloak(
  page: Page,
  username: string,
): Promise<void> {
  if (!page.url().includes("/login")) {
    await page.goto("/login");
  }
  await page
    .getByRole("button", { name: /sign in/i })
    .first()
    .waitFor({ state: "visible" });
  await page
    .getByRole("button", { name: /sign in/i })
    .first()
    .click();
  await page.waitForURL(/realms\/coa-local-test/);
  await page
    .getByRole("textbox", { name: /username|user name/i })
    .fill(username);
  await page.getByRole("textbox", { name: /password/i }).fill(testPassword);
  await page.getByRole("button", { name: /sign in|log in/i }).click();
  await page.waitForURL(
    (url) =>
      !url.pathname.startsWith("/authenticate") && url.pathname !== "/login",
    {
      timeout: 30_000,
    },
  );
}

/** One authenticated GET from inside the page session. */
export async function fetchJson(
  page: Page,
  path: string,
): Promise<Record<string, unknown> & { status?: number }> {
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

/** Assert a Cloudscape Select shows the placeholder, open it, pick an option. */
export async function pickSelectOption(
  page: Page,
  placeholder: string,
  option: string,
): Promise<void> {
  await page.getByText(placeholder).click();
  await page.getByRole("option", { name: option }).click();
  await expect(page.getByText(option).first()).toBeVisible();
}
