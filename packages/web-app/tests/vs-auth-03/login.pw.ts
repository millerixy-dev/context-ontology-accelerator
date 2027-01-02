// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-AUTH-03 browser acceptance on both local identity platforms.
 *
 * These tests drive the real authorization-code + PKCE S256 flow through the
 * real Keycloak and Casdoor login forms, then call the loopback verify probe
 * with the resulting access token. The browser only renders the login page;
 * the OIDC protocol layer runs in the test process via `OidcClient`
 * (oidc-client-ts 3.x moved `createSigninRequest` there, and Node 22 provides
 * the WebCrypto/fetch globals with an in-memory Storage shim) because
 * `page.evaluate` closures cannot carry Node imports into the page. The
 * Casdoor cases pass the RFC 8707 `resource` indicator through the same native
 * oidc-client-ts setting the web app uses, so a token that satisfies the local
 * API proves the configuration reaches the authorization request. They log in
 * with the registered MCP client because its loopback callback is free: the web
 * client's callback is the running web app, which would consume the single-use
 * authorization code before this harness exchanges it. The web client's own
 * Casdoor token path stays covered by `scripts/vs-auth-03/acceptance`.
 *
 * They run only through the sibling `playwright.config.ts`
 * (`pnpm --filter coa-web-app exec playwright test -c tests/vs-auth-03`) after
 * `scripts/vs-auth-03/acceptance/run_matrix.py --serve` is up. No trace, video
 * or persistent screenshot is produced; credentials arrive through the
 * environment only and no token is ever written to disk.
 */

import { expect, test, type Page } from "@playwright/test";
import http from "node:http";
import { OidcClient, WebStorageStateStore } from "oidc-client-ts";

const probeURL = process.env.COA_VSAUTH03_PROBE_URL ?? "http://127.0.0.1:8932";
const keycloakIssuer =
  process.env.COA_VSAUTH03_KEYCLOAK_ISSUER ??
  "http://127.0.0.1:8081/realms/coa-local-test";
const casdoorIssuer =
  process.env.COA_VSAUTH03_CASDOOR_ISSUER ?? "https://127.0.0.1:18443";
const keycloakUsername =
  process.env.COA_VSAUTH03_KEYCLOAK_USERNAME ?? "vs-auth03-acceptance";
const keycloakPassword = process.env.COA_VSAUTH02_TEST_PASSWORD ?? "";
const casdoorUsername = process.env.COA_VSAUTH03_CASDOOR_USERNAME ?? "alice";
const casdoorPassword = process.env.COA_VSAUTH03_TEST_PASSWORD ?? "";

const KEYCLOAK_CLIENT_ID = "coa-local-web";
const KEYCLOAK_REDIRECT_URI = "http://127.0.0.1:8901/callback";
const KEYCLOAK_AUDIENCE = "coa-local-api";
const CASDOOR_CLIENT_ID = "coa-casdoor-mcp";
const CASDOOR_REDIRECT_URI = "http://127.0.0.1:8902/callback";
const CASDOOR_RESOURCE = "https://coa.local/api";
const RETAIL_NAMESPACE = "11111111-1111-4111-8111-111111111111";
const LOGISTICS_NAMESPACE = "22222222-2222-4222-8222-222222222222";

interface Session {
  accessToken: string;
  idToken: string;
  subject: string;
  audiences: string[];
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

function newOidcClient(settings: {
  authority: string;
  clientId: string;
  redirectUri: string;
  resource?: string;
}): OidcClient {
  return new OidcClient({
    authority: settings.authority,
    client_id: settings.clientId,
    redirect_uri: settings.redirectUri,
    scope: "openid profile email",
    response_type: "code",
    resource: settings.resource,
    stateStore: new WebStorageStateStore({
      store: new MemoryStorage() as unknown as Storage,
    }),
  });
}

/** Read one token's `aud` claim without verifying it; used for assertions only. */
function audiencesOf(token: string): string[] {
  const payload = token.split(".")[1] ?? "";
  const claims = JSON.parse(
    Buffer.from(payload, "base64url").toString("utf8"),
  ) as { aud?: string | string[] };
  if (Array.isArray(claims.aud)) return claims.aud;
  return typeof claims.aud === "string" ? [claims.aud] : [];
}

async function completeKeycloakLogin(
  page: Page,
  signinUrl: string,
): Promise<URL> {
  await page.goto(signinUrl);
  await page
    .getByRole("textbox", { name: /username|user name/i })
    .fill(keycloakUsername);
  await page.getByRole("textbox", { name: /password/i }).fill(keycloakPassword);
  await page.getByRole("button", { name: /sign in|log in/i }).click();
  await page.waitForURL(`${KEYCLOAK_REDIRECT_URI}*`);
  return new URL(page.url());
}

async function completeCasdoorLogin(
  page: Page,
  signinUrl: string,
): Promise<URL> {
  await page.goto(signinUrl);
  await page.locator("#username").fill(casdoorUsername);
  await page.locator("#password").fill(casdoorPassword);
  await page.getByRole("button", { name: /^sign in$/i }).click();
  await page.waitForURL(`${CASDOOR_REDIRECT_URI}*`);
  return new URL(page.url());
}

async function keycloakLogin(page: Page): Promise<Session> {
  const client = newOidcClient({
    authority: keycloakIssuer,
    clientId: KEYCLOAK_CLIENT_ID,
    redirectUri: KEYCLOAK_REDIRECT_URI,
  });
  const request = await client.createSigninRequest({});
  const redirect = await completeKeycloakLogin(page, request.url);
  const response = await client.processSigninResponse(redirect.toString());
  expect(response.profile.iss).toBe(keycloakIssuer);
  return {
    accessToken: response.access_token ?? "",
    idToken: response.id_token ?? "",
    subject: response.profile.sub ?? "",
    audiences: audiencesOf(response.access_token ?? ""),
  };
}

async function casdoorLogin(
  page: Page,
  options: { resource?: string } = {},
): Promise<Session> {
  const client = newOidcClient({
    authority: casdoorIssuer,
    clientId: CASDOOR_CLIENT_ID,
    redirectUri: CASDOOR_REDIRECT_URI,
    resource: options.resource,
  });
  const request = await client.createSigninRequest({});
  const redirect = await completeCasdoorLogin(page, request.url);
  const response = await client.processSigninResponse(redirect.toString());
  expect(response.profile.iss).toBe(casdoorIssuer);
  return {
    accessToken: response.access_token ?? "",
    idToken: response.id_token ?? "",
    subject: response.profile.sub ?? "",
    audiences: audiencesOf(response.access_token ?? ""),
  };
}

async function verify(
  page: Page,
  namespace: string,
  token: string,
): Promise<number> {
  const response = await page.request.get(
    `${probeURL}/_verify/namespaces/${namespace}`,
    { headers: { Authorization: `Bearer ${token}` } },
  );
  return response.status();
}

test.describe("VS-AUTH-03 dual-platform browser acceptance", () => {
  // Loopback stubs for the two client redirect targets. In the real
  // integration the web app listens here; the harness only needs the
  // navigation to commit so the code + state query stays observable.
  const stubs: http.Server[] = [];

  test.beforeAll(async () => {
    for (const port of [8901, 8902]) {
      const stub = http.createServer((_request, response) => {
        response.writeHead(200, { "content-type": "text/html" });
        response.end("<!doctype html><body>callback</body>");
      });
      await new Promise<void>((resolve, reject) => {
        stub.once("error", reject);
        stub.listen(port, "127.0.0.1", () => resolve());
      });
      stubs.push(stub);
    }
  });

  test.afterAll(async () => {
    for (const stub of stubs) {
      await new Promise<void>((resolve) => stub.close(() => resolve()));
    }
  });

  test.describe("Keycloak configuration", () => {
    test.skip(
      () => keycloakPassword === "",
      "set COA_VSAUTH02_TEST_PASSWORD to run",
    );

    test("real browser login reaches the authorized domain", async ({
      page,
    }) => {
      const session = await keycloakLogin(page);
      expect(session.audiences).toContain(KEYCLOAK_AUDIENCE);
      expect(await verify(page, RETAIL_NAMESPACE, session.accessToken)).toBe(
        200,
      );
    });

    test("cross-domain request is denied", async ({ page }) => {
      const session = await keycloakLogin(page);
      expect(await verify(page, LOGISTICS_NAMESPACE, session.accessToken)).toBe(
        403,
      );
    });

    test("ID tokens never satisfy the local API", async ({ page }) => {
      const session = await keycloakLogin(page);
      expect(await verify(page, RETAIL_NAMESPACE, session.idToken)).toBe(401);
    });
  });

  test.describe("Casdoor configuration", () => {
    test.use({ ignoreHTTPSErrors: true });
    test.skip(
      () => casdoorPassword === "",
      "set COA_VSAUTH03_TEST_PASSWORD to run",
    );

    test("resource-carrying login reaches the authorized domain", async ({
      page,
    }) => {
      const session = await casdoorLogin(page, {
        resource: CASDOOR_RESOURCE,
      });
      expect(session.audiences).toContain(CASDOOR_RESOURCE);
      expect(await verify(page, RETAIL_NAMESPACE, session.accessToken)).toBe(
        200,
      );
    });

    test("login without the resource indicator is rejected", async ({
      page,
    }) => {
      const session = await casdoorLogin(page);
      expect(session.audiences).not.toContain(CASDOOR_RESOURCE);
      expect(await verify(page, RETAIL_NAMESPACE, session.accessToken)).toBe(
        401,
      );
    });

    test("cross-domain request is denied", async ({ page }) => {
      const session = await casdoorLogin(page, {
        resource: CASDOOR_RESOURCE,
      });
      expect(await verify(page, LOGISTICS_NAMESPACE, session.accessToken)).toBe(
        403,
      );
    });

    test("ID tokens never satisfy the local API", async ({ page }) => {
      const session = await casdoorLogin(page, {
        resource: CASDOOR_RESOURCE,
      });
      expect(await verify(page, RETAIL_NAMESPACE, session.idToken)).toBe(401);
    });
  });

  test.describe("switch back to the Keycloak configuration", () => {
    test.use({ ignoreHTTPSErrors: true });
    test.skip(
      () => keycloakPassword === "" || casdoorPassword === "",
      "set both platform passwords to run",
    );

    test("the original Keycloak user still reaches the authorized domain", async ({
      page,
    }) => {
      const casdoorSession = await casdoorLogin(page, {
        resource: CASDOOR_RESOURCE,
      });
      expect(
        await verify(page, RETAIL_NAMESPACE, casdoorSession.accessToken),
      ).toBe(200);
      const keycloakSession = await keycloakLogin(page);
      expect(
        await verify(page, RETAIL_NAMESPACE, keycloakSession.accessToken),
      ).toBe(200);
    });
  });
});
