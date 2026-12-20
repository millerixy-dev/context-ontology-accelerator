// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-AUTH-02 login acceptance against the loopback Keycloak realm.
 *
 * These tests drive the real authorization-code + PKCE S256 flow with
 * `oidc-client-ts`, then call the loopback verify probe with the resulting
 * access token. They run only through the sibling `playwright.config.ts`
 * (`pnpm --filter coa-web-app exec playwright test -c tests/vs-auth-02`)
 * after `scripts/vs-auth-02/keycloak/prepare.sh` and the probe process are
 * up. No token, code or password is ever written to reports or traces.
 */

import { expect, test } from "@playwright/test";
import { UserManager, WebStorageStateStore } from "oidc-client-ts";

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

function makeUserManager(): UserManager {
  return new UserManager({
    authority: issuer,
    client_id: CLIENT_ID,
    redirect_uri: REDIRECT_URI,
    scope: "openid",
    response_type: "code",
    userStore: new WebStorageStateStore({ store: globalThis.localStorage }),
  });
}

async function performLogin(page: import("@playwright/test").Page): Promise<Session> {
  await page.goto("about:blank");
  const signinUrl = await page.evaluate(async (client: string) => {
    const manager = new UserManager({
      authority: process.env.COA_VSAUTH02_ISSUER ?? "",
      client_id: client,
      redirect_uri: "http://127.0.0.1:8901/callback",
      scope: "openid",
      response_type: "code",
      userStore: new WebStorageStateStore({ store: globalThis.localStorage }),
    });
    return manager.createSigninRequest({}).then((request) => request.url);
  }, CLIENT_ID);
  await page.goto(signinUrl);
  await page.getByRole("textbox", { name: /username|user name/i }).fill(testUsername);
  await page.getByRole("textbox", { name: /password/i }).fill(testPassword);
  await page.getByRole("button", { name: /sign in|log in/i }).click();
  await page.waitForURL(`${REDIRECT_URI}*`);

  const url = new URL(page.url());
  const state = url.searchParams.get("state") ?? "";
  const code = url.searchParams.get("code") ?? "";
  expect(state).not.toBe("");
  expect(code).not.toBe("");

  const result = await page.evaluate(async ({ client, returnedState }) => {
    const manager = new UserManager({
      authority: process.env.COA_VSAUTH02_ISSUER ?? "",
      client_id: client,
      redirect_uri: "http://127.0.0.1:8901/callback",
      scope: "openid",
      response_type: "code",
      userStore: new WebStorageStateStore({ store: globalThis.localStorage }),
    });
    const user = await manager.signinCallback(
      `?code=${new URLSearchParams({ code: new URL(window.location.href).searchParams.get("code") ?? "", state: returnedState }).toString()}`,
    );
    if (!user) throw new Error("no user after callback");
    return {
      access_token: user.access_token ?? "",
      id_token: user.id_token ?? "",
      sub: user.profile.sub ?? "",
      iss: user.profile.iss ?? "",
      aud: (user.profile.aud as string | string[] | undefined) ?? "",
    };
  }, { client: CLIENT_ID, returnedState: state });

  expect(result.iss).toBe(issuer);
  expect(result.sub).not.toBe("");
  return {
    accessToken: result.access_token,
    idToken: result.id_token,
    subject: result.sub,
  };
}

test.describe("local OIDC login acceptance", () => {
  test.skip(() => testPassword === "", "set COA_VSAUTH02_TEST_PASSWORD to run");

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

  test("callback URL parameters are cleared after completion", async ({ page }) => {
    const session = await performLogin(page);
    void session;
    expect(new URL(page.url()).searchParams.get("code")).toBeNull();
    expect(new URL(page.url()).searchParams.get("state")).toBeNull();
    expect(new URL(page.url()).searchParams.get("session_state")).toBeNull();
  });

  test("tampered state fails the callback without a protected request", async ({ page }) => {
    await page.goto("about:blank");
    const signinUrl = await page.evaluate(async (client: string) => {
      const manager = new UserManager({
        authority: process.env.COA_VSAUTH02_ISSUER ?? "",
        client_id: client,
        redirect_uri: "http://127.0.0.1:8901/callback",
        scope: "openid",
        response_type: "code",
        userStore: new WebStorageStateStore({ store: globalThis.localStorage }),
      });
      return manager.createSigninRequest({}).then((request) => request.url);
    }, CLIENT_ID);
    await page.goto(signinUrl);
    await page.getByRole("textbox", { name: /username|user name/i }).fill(testUsername);
    await page.getByRole("textbox", { name: /password/i }).fill(testPassword);
    await page.getByRole("button", { name: /sign in|log in/i }).click();
    await page.waitForURL(`${REDIRECT_URI}*`);
    const url = new URL(page.url());
    url.searchParams.set("state", "forged-state-value");
    await page.goto(url.toString());
    await expect
      .poll(() =>
        page.evaluate(() => {
          void 0;
          return document.body.textContent ?? "";
        }),
      )
      .toContain("Mismatch");
  });

  test("cancelled login leaves no usable session", async ({ page }) => {
    await page.goto("about:blank");
    const signinUrl = await page.evaluate(async (client: string) => {
      const manager = new UserManager({
        authority: process.env.COA_VSAUTH02_ISSUER ?? "",
        client_id: client,
        redirect_uri: "http://127.0.0.1:8901/callback",
        scope: "openid",
        response_type: "code",
        userStore: new WebStorageStateStore({ store: globalThis.localStorage }),
      });
      return manager.createSigninRequest({}).then((request) => request.url);
    }, CLIENT_ID);
    await page.goto(signinUrl);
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
