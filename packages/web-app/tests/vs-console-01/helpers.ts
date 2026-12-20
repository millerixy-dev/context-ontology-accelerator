// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Shared helpers for the VS-CONSOLE-01 acceptance tests: the page-size fixture
 * (design §6) and the sanitized network audit.
 */

import type { Page, Route } from "@playwright/test";

/** The only control-plane paths the console may call in local mode. */
export const ALLOWED_LOCAL_API_PATHS = [
  "/local-api/principals/me/grants",
  "/local-api/roles",
  "/local-api/namespaces",
  "/local-api/namespaces/x/roles/y", // parameterized; matched by pattern below
] as const;

export interface NetworkAudit {
  localApi: { path: string; query: string; requestId: string | null }[];
  external: string[];
}

/**
 * Record every local API exchange through its RESPONSE: the request id is
 * minted server-side and only exists on the response headers.
 */
export function installResponseAudit(page: Page): {
  exchanges: { path: string; query: string; status: number; requestId: string | null; body: () => Promise<unknown> }[];
} {
  const exchanges: { path: string; query: string; status: number; requestId: string | null; body: () => Promise<unknown> }[] = [];
  page.on("response", (response) => {
    const url = new URL(response.url());
    if (url.pathname.startsWith("/local-api/")) {
      exchanges.push({
        path: url.pathname,
        // The final URL: a route fixture may rewrite the query (page-size
        // injection), so the response carries what the server actually saw.
        query: url.search,
        status: response.status(),
        requestId: response.headers()["x-amzn-requestid"] ?? null,
        body: () => response.json() as Promise<unknown>,
      });
    }
  });
  return { exchanges };
}

/** Track every request: local API paths with their request ids, everything else by host. */
export function installNetworkAudit(page: Page): NetworkAudit {
  const audit: NetworkAudit = { localApi: [], external: [] };
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.pathname.startsWith("/local-api/")) {
      audit.localApi.push({
        path: url.pathname,
        query: url.search,
        requestId: request.headers()["x-amzn-requestid"] ?? null,
      });
    } else if (!url.host.startsWith("127.0.0.1") && !url.host.startsWith("localhost")) {
      audit.external.push(url.host);
    }
  });
  return audit;
}

/**
 * The P02 pagination fixture: when enabled, every page request of the caller's
 * own grants and the namespace listing is rewritten to `maxResults=1` while
 * the original `nextToken` and credentials are preserved and the real backend
 * answers. Explicit page sizes are never overridden.
 */
export function installProfilePageSizeOne(page: Page): void {
  const rewrite = (route: Route): void => {
    const url = new URL(route.request().url());
    if (!url.searchParams.has("maxResults")) {
      url.searchParams.set("maxResults", "1");
    }
    void route.continue({ url: url.toString() });
  };
  page.route("**/local-api/principals/me/grants*", rewrite);
  page.route("**/local-api/namespaces*", rewrite);
}

/**
 * Complete the real Keycloak login form from the console's login page.
 * Returns after the browser lands back in the console.
 */
export async function loginThroughKeycloak(
  page: Page,
  username: string,
  password: string,
): Promise<void> {
  // A pending post-logout redirect may still be in flight; going to /login
  // again would race it. Wait for the console's own sign-in button instead.
  if (!page.url().endsWith("/login")) {
    await page.goto("/login");
  }
  await page.getByRole("button", { name: /sign in/i }).first().waitFor({ state: "visible" });
  await page.getByRole("button", { name: /sign in/i }).first().click();
  await page.waitForURL(/realms\/coa-local-test/);
  await page.getByRole("textbox", { name: /username|user name/i }).fill(username);
  await page.getByRole("textbox", { name: /password/i }).fill(password);
  await page.getByRole("button", { name: /sign in|log in/i }).click();
  // The callback lands on /authenticate/ and the console forwards to /profile.
  await page.waitForURL("**/profile");
}

/** Open the user menu and sign out; the console returns to the login page. */
export async function signOut(page: Page): Promise<void> {
  await page.getByRole("button", { name: /user menu/i }).click();
  await page.getByRole("menuitem", { name: /sign out/i }).click();
  await page.waitForURL("**/login");
}
