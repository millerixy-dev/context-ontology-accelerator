// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-AUTH-02 login acceptance against the loopback Keycloak realm.
 *
 * These tests drive the real authorization-code + PKCE S256 flow, then call
 * the loopback verify probe with the resulting access token. The browser only
 * renders the real Keycloak login form; the OIDC protocol layer runs in the
 * test process via `OidcClient` (oidc-client-ts 3.x moved `createSigninRequest`
 * there, and Node 22 provides the WebCrypto/fetch globals with an in-memory
 * Storage shim) because `page.evaluate` closures cannot carry Node imports
 * into the page. They run only through the sibling `playwright.config.ts`
 * (`pnpm --filter coa-web-app exec playwright test -c tests/vs-auth-02`)
 * after `scripts/vs-auth-02/keycloak/prepare.sh` and the probe process are
 * up. No trace, video or persistent screenshot is produced (evidence stays
 * sanitized); credentials arrive through the environment only.
 */

import { expect, test } from "@playwright/test";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { OidcClient, WebStorageStateStore } from "oidc-client-ts";

const issuer = process.env.COA_VSAUTH02_ISSUER ?? "http://127.0.0.1:8081/realms/coa-local-test";
const probeURL = process.env.COA_VSAUTH02_PROBE_URL ?? "http://127.0.0.1:8903";
const testUsername = process.env.COA_VSAUTH02_TEST_USERNAME ?? "vs-auth02-acceptance";
const testPassword = process.env.COA_VSAUTH02_TEST_PASSWORD ?? "";

const CLIENT_ID = "coa-local-web";
const REDIRECT_URI = "http://127.0.0.1:8901/callback";
const RETAIL_NAMESPACE = "11111111-1111-4111-8111-111111111111";

interface Session {
  accessToken: string;
  idToken: string;
  subject: string;
}

/** Minimal Storage implementation for Node-side oidc-client-ts state. */
class MemoryStorage {
  private readonly entries = new Map<string, string>();

  get length(): number {
    return this.entries.size;
  }

  clear(): void {
    this.entries.clear();
  }

  getItem(key: string): string | null {
    return this.entries.get(key) ?? null;
  }

  key(index: number): string | null {
    return [...this.entries.keys()][index] ?? null;
  }

  removeItem(key: string): void {
    this.entries.delete(key);
  }

  setItem(key: string, value: string): void {
    this.entries.set(key, value);
  }
}

function newOidcClient(): { client: OidcClient; stateStore: WebStorageStateStore; storage: MemoryStorage } {
  const storage = new MemoryStorage();
  const stateStore = new WebStorageStateStore({ store: storage as unknown as Storage });
  const client = new OidcClient({
    authority: issuer,
    client_id: CLIENT_ID,
    redirect_uri: REDIRECT_URI,
    scope: "openid",
    response_type: "code",
    stateStore,
  });
  return { client, stateStore, storage };
}

/** Real login form interaction; returns the final redirect URL on 127.0.0.1:8901. */
async function completeLoginForm(page: import("@playwright/test").Page, signinUrl: string): Promise<URL> {
  await page.goto(signinUrl);
  await page.getByRole("textbox", { name: /username|user name/i }).fill(testUsername);
  await page.getByRole("textbox", { name: /password/i }).fill(testPassword);
  await page.getByRole("button", { name: /sign in|log in/i }).click();
  await page.waitForURL(`${REDIRECT_URI}*`);
  return new URL(page.url());
}

async function performLogin(page: import("@playwright/test").Page): Promise<Session> {
  const { client } = newOidcClient();
  const request = await client.createSigninRequest({});
  const redirect = await completeLoginForm(page, request.url);
  const response = await client.processSigninResponse(redirect.toString());
  expect(response.profile.iss).toBe(issuer);
  expect(response.profile.sub).not.toBe("");
  return {
    accessToken: response.access_token ?? "",
    idToken: response.id_token ?? "",
    subject: response.profile.sub ?? "",
  };
}

test.describe("local OIDC login acceptance", () => {
  test.skip(() => testPassword === "", "set COA_VSAUTH02_TEST_PASSWORD to run");

  // Loopback stub for the client redirect target. In the real integration the
  // web app listens here; the harness only needs the navigation to commit so
  // the code + state query stays observable.
  let callbackStub: http.Server | undefined;

  test.beforeAll(async () => {
    callbackStub = http.createServer((request, response) => {
      response.writeHead(200, { "content-type": "text/html" });
      response.end("<!doctype html><body>callback</body>");
    });
    await new Promise<void>((resolve, reject) => {
      callbackStub?.once("error", reject);
      callbackStub?.listen(8901, "127.0.0.1", () => resolve());
    });
  });

  test.afterAll(async () => {
    await new Promise<void>((resolve) => callbackStub?.close(() => resolve()));
  });

  test("real login yields an access token that satisfies the local API", async ({ page }) => {
    const session = await performLogin(page);
    const response = await page.request.get(`${probeURL}/_verify/namespaces/${RETAIL_NAMESPACE}`, {
      headers: { Authorization: `Bearer ${session.accessToken}` },
    });
    expect(response.status()).toBe(200);
    const body = await response.json();
    expect(body.decision).toBe("allowed");
  });

  test("ID tokens never satisfy the local API", async ({ page }) => {
    const session = await performLogin(page);
    const response = await page.request.get(`${probeURL}/_verify/namespaces/${RETAIL_NAMESPACE}`, {
      headers: { Authorization: `Bearer ${session.idToken}` },
    });
    expect(response.status()).toBe(401);
  });

  test("callback completion leaves no pending signin state", async ({ page }) => {
    const { client, stateStore } = newOidcClient();
    const request = await client.createSigninRequest({});
    const redirect = await completeLoginForm(page, request.url);
    await client.processSigninResponse(redirect.toString());
    // The harness keeps no queued signin state; URL parameter cleanup is the
    // real app's history.replaceState duty and is recorded as an integration
    // delta in the acceptance report.
    const keys = await stateStore.getAllKeys();
    expect(keys).toHaveLength(0);
  });

  test("tampered state fails the callback without a protected request", async ({ page }) => {
    const { client } = newOidcClient();
    const request = await client.createSigninRequest({});
    const redirect = await completeLoginForm(page, request.url);
    redirect.searchParams.set("state", "forged-state-value");
    let callbackError = "";
    try {
      await client.processSigninResponse(redirect.toString());
    } catch (error) {
      callbackError = error instanceof Error ? error.message : String(error);
    }
    expect(callbackError).toMatch(/no matching state|mismatch/i);
    // no usable session was created, so no protected request may succeed
    const probe = await page.request.get(`${probeURL}/_verify/namespaces/${RETAIL_NAMESPACE}`);
    expect(probe.status()).toBe(401);
  });

  test("authorization-code replay is rejected", async ({ page }) => {
    const { client } = newOidcClient();
    const first = await client.createSigninRequest({});
    const redirect = await completeLoginForm(page, first.url);
    await client.processSigninResponse(redirect.toString());
    // replay the consumed code against a fresh, unused state: the token
    // endpoint must reject it and no usable session may result
    const second = await client.createSigninRequest({});
    const code = redirect.searchParams.get("code") ?? "";
    const replayURL = `${REDIRECT_URI}?code=${encodeURIComponent(code)}&state=${encodeURIComponent(second.state.id)}`;
    let replayError = "";
    try {
      await client.processSigninResponse(replayURL);
    } catch (error) {
      replayError = error instanceof Error ? error.message : String(error);
    }
    expect(replayError).not.toBe("");
    const probe = await page.request.get(`${probeURL}/_verify/namespaces/${RETAIL_NAMESPACE}`);
    expect(probe.status()).toBe(401);
  });

  test("cancelled login leaves no usable session", async ({ page }) => {
    const { client } = newOidcClient();
    const request = await client.createSigninRequest({});
    await page.goto(request.url);
    const backLink = page.getByRole("link", { name: /back|cancel/i });
    if (await backLink.count()) {
      await backLink.click();
    } else {
      await page.goto("about:blank");
    }
    const probe = await page.request.get(`${probeURL}/_verify/namespaces/${RETAIL_NAMESPACE}`);
    expect(probe.status()).toBe(401);
  });
});
