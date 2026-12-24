// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Shared helpers for the vs-native-namespace-identity browser acceptance.
 *
 * Every script drives the unmodified native console (default vite config, no
 * localProfile) served by the dev server against the loopback Keycloak realm,
 * the ApiGatewayEventAdapter entry with control-plane routes (:8337) and the
 * private namespace compat listener (:8338). Passwords come from the
 * environment only (COA_NNI_TEST_PASSWORD); nothing sensitive lives in the
 * repo or the test process logs.
 */
import { readFileSync } from "node:fs";
import { expect, type Page } from "@playwright/test";

export const adminUser = process.env.COA_NNI_ADMIN_USER ?? "nni-admin";
export const stewardUser = process.env.COA_NNI_STEWARD_USER ?? "nni-steward";
export const outsiderUser = process.env.COA_NNI_OUTSIDER_USER ?? "nni-outsider";
export const nobodyUser = process.env.COA_NNI_NOBODY_USER ?? "nni-nobody";
export const adminEmail = `${adminUser}@example.com`;
export const stewardEmail = `${stewardUser}@example.com`;
export const outsiderEmail = `${outsiderUser}@example.com`;
export const nobodyEmail = `${nobodyUser}@example.com`;
export const testPassword = process.env.COA_NNI_TEST_PASSWORD ?? "";

/**
 * The two namespaces the N03 UI-creation test wrote to the evidence manifest.
 * Permissions acceptance (N05–N07) grants domain roles in exactly these UUIDs
 * so no namespace is ever preseeded by a fixture.
 */
export interface UiNamespaceRef {
  name: string;
  displayName: string;
  language: string;
  owner: string;
  id: string;
}

export function readUiNamespacesManifest(): {
  alpha: UiNamespaceRef;
  beta: UiNamespaceRef;
  apiOrigin: string;
} {
  const manifestPath =
    process.env.COA_NNI_MANIFEST_PATH ??
    `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/ui-namespaces.json`;
  return JSON.parse(readFileSync(manifestPath, "utf8"));
}

/** The native console is live only when a fixture password is supplied. */
export const liveEnabled = testPassword !== "";

/** The entry's API origin: where the generated client sends control-plane calls. */
export const apiOrigin =
  process.env.COA_NNI_API_ORIGIN ?? "http://127.0.0.1:8337";

export interface ApiExchange {
  method: string;
  path: string;
  query: string;
  status: number;
  body: () => Promise<unknown>;
}

/**
 * Record every control-plane exchange at the entry: responses on the API
 * origin paths the native console calls (namespaces, roles, grants,
 * principals). Response bodies stay lazy so nothing is read twice.
 */
export function installApiAudit(page: Page): { exchanges: ApiExchange[] } {
  const exchanges: ApiExchange[] = [];
  page.on("response", (response) => {
    const url = new URL(response.url());
    if (url.origin !== apiOrigin) return;
    const path = url.pathname;
    if (
      path === "/namespaces" ||
      path.startsWith("/namespaces/") ||
      path === "/roles" ||
      path === "/grants" ||
      path.startsWith("/grants/") ||
      path.startsWith("/principals/")
    ) {
      exchanges.push({
        method: response.request().method(),
        path,
        query: url.search,
        status: response.status(),
        body: () => response.json() as Promise<unknown>,
      });
    }
  });
  return { exchanges };
}

/** Every request that leaves loopback origins, by host — the external audit. */
export function installExternalAudit(page: Page): { external: string[] } {
  const external: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (
      !url.host.startsWith("127.0.0.1") &&
      !url.host.startsWith("localhost")
    ) {
      external.push(url.host);
    }
  });
  return { external };
}

/**
 * The page session's own OIDC ID token, read back from the storage keys the
 * native OIDC client wrote. The token never enters the test process —
 * callers pass it straight into a page.evaluate fetch.
 */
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

/** Open the user menu and sign out; the native app returns to /login. */
export async function signOut(page: Page): Promise<void> {
  await page.getByRole("button", { name: /user menu/i }).click();
  const item = page.getByRole("menuitem", { name: /sign out/i });
  if (await item.isVisible().catch(() => false)) {
    await item.click();
  } else {
    await page
      .getByText(/sign out/i)
      .first()
      .click();
  }
  // Keycloak may interpose a logout confirmation before the redirect back.
  await page
    .getByRole("button", { name: /sign out|yes|continue/i })
    .first()
    .click({ timeout: 3000 })
    .catch(() => undefined);
  await page.waitForURL("**/login", { timeout: 30_000 });
}

/**
 * One authenticated fetch from inside the page session, so every call carries
 * the real signed-in identity's ID token (never a test-side token). Returns
 * the response status only.
 */
export async function fetchAs(
  page: Page,
  options: { method: string; path: string; body?: unknown },
): Promise<number> {
  return page.evaluate(
    async ({ origin, token, method, path, body }) => {
      const headers: Record<string, string> = {
        Authorization: `Bearer ${token}`,
      };
      if (body !== undefined) headers["Content-Type"] = "application/json";
      const response = await fetch(`${origin}${path}`, {
        method,
        headers,
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
      });
      return response.status;
    },
    {
      origin: apiOrigin,
      token: await pageIdToken(page),
      method: options.method,
      path: options.path,
      body: options.body,
    },
  );
}

/** Native list body for one namespace's grants, read as the page identity. */
export async function listGrantsAs(
  page: Page,
  namespaceId: string,
): Promise<{
  grants?: { principalId?: string; role?: string; grantId?: string }[];
}> {
  return page.evaluate(
    async ({ origin, token, namespaceId }) => {
      const response = await fetch(
        `${origin}/namespaces/${namespaceId}/grants`,
        {
          headers: { Authorization: `Bearer ${token}` },
        },
      );
      if (!response.ok) throw new Error(`list grants -> ${response.status}`);
      return response.json();
    },
    { origin: apiOrigin, token: await pageIdToken(page), namespaceId },
  );
}

/**
 * Remove every listed email's domain grant the signed-in admin can see,
 * wherever it lives. Grants from earlier runs (older manifest pairs) must not
 * survive into this run's assertions, and the admin owns every UI-created
 * namespace, so the sweep walks the whole namespace list instead of trusting
 * the manifest pair. Namespaces the admin cannot read hold no grant this
 * suite created and are skipped.
 */
export async function sweepDomainGrants(
  page: Page,
  emails: string[],
): Promise<void> {
  const result = await page.evaluate(
    async ({ origin, token, emails }) => {
      const headers = { Authorization: `Bearer ${token}` };
      const namespaceIds: string[] = [];
      let nextToken: string | null = null;
      do {
        const url = `${origin}/namespaces${
          nextToken ? `?nextToken=${encodeURIComponent(nextToken)}` : ""
        }`;
        const list = await fetch(url, { headers });
        if (!list.ok) return `namespaces-${list.status}`;
        const body = (await list.json()) as {
          namespaces?: { namespaceId?: string }[];
          nextToken?: string;
        };
        for (const ns of body.namespaces ?? []) {
          if (ns.namespaceId) namespaceIds.push(ns.namespaceId);
        }
        nextToken = body.nextToken ?? null;
      } while (nextToken);

      for (const nsId of namespaceIds) {
        const grants = await fetch(`${origin}/namespaces/${nsId}/grants`, {
          headers,
        });
        if (!grants.ok) continue;
        const body = (await grants.json()) as {
          grants?: { principalId?: string; grantId?: string }[];
        };
        for (const grant of body.grants ?? []) {
          if (emails.includes(grant.principalId ?? "") && grant.grantId) {
            const removed = await fetch(
              `${origin}/namespaces/${nsId}/grants/${grant.grantId}`,
              { method: "DELETE", headers },
            );
            if (!removed.ok && removed.status !== 404)
              return `delete-${removed.status}`;
          }
        }
      }
      return "clean";
    },
    { origin: apiOrigin, token: await pageIdToken(page), emails },
  );
  expect(result).toBe("clean");
}
