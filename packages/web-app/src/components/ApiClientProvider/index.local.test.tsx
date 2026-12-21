// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 task 5.1: the ontology API client must carry the Web access
 * token in local console mode (the /local-api gate validates issuer, audience
 * and the Web client binding against the access token — never the ID token).
 *
 * These assertions pin the branch that keeps the AWS behavior untouched: the
 * cloud runtime still uses getIdToken, and a local request never falls back to
 * it. Every request re-reads the token so an account switch or renewal cannot
 * keep sending a stale bearer, and the same-origin `/local-api` prefix is
 * preserved verbatim for the vite proxy.
 */
import React from "react";
import { render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiClientProvider, ApiError, useApiClient } from "./index";
import { RuntimeConfigContext, type RuntimeContext } from "../RuntimeContext";
import { OIDCProvider } from "@auth";

vi.mock("@auth", () => ({
  OIDCProvider: { build: vi.fn() },
  UserProvider: ({ children }: { children: React.ReactNode }) => children,
}));

const localConfig: RuntimeContext = {
  region: "us-east-1",
  authority: "http://127.0.0.1:8081/realms/coa-local-test",
  clientId: "coa-local-web",
  apiEndpoint: "/local-api",
  localProfile: true,
  localOntology: true,
  oidcConfig: {
    authority: "http://127.0.0.1:8081/realms/coa-local-test",
    clientId: "coa-local-web",
  },
};

const awsConfig: RuntimeContext = {
  region: "us-east-1",
  authority: "https://auth.example.com",
  clientId: "cloud-web",
  apiEndpoint: "https://api.example.com/",
  oidcConfig: {
    authority: "https://auth.example.com",
    clientId: "cloud-web",
  },
};

let captured: ReturnType<typeof useApiClient> | undefined;

function Probe() {
  captured = useApiClient();
  return null;
}

function renderClient(config: RuntimeContext): NonNullable<typeof captured> {
  render(
    <RuntimeConfigContext.Provider value={config}>
      <ApiClientProvider>
        <Probe />
      </ApiClientProvider>
    </RuntimeConfigContext.Provider>,
  );
  if (!captured) throw new Error("provider did not supply a client");
  return captured;
}

const getAccessToken = vi.fn();
const getIdToken = vi.fn();

function okResponse(body = "{}") {
  return {
    ok: true,
    status: 200,
    headers: new Headers({ "content-type": "application/json" }),
    text: () => Promise.resolve(body),
  };
}

describe("ApiClientProvider local access-token branch", () => {
  beforeEach(() => {
    captured = undefined;
    vi.clearAllMocks();
    getAccessToken.mockResolvedValue("access-token");
    getIdToken.mockResolvedValue("id-token");
    vi.mocked(OIDCProvider.build).mockReturnValue({
      getAccessToken,
      getIdToken,
      getUser: vi.fn().mockResolvedValue({ expires_at: 4_100_000_000 }),
    } as unknown as OIDCProvider);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(okResponse()));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends the access token and never the ID token in local mode", async () => {
    const client = renderClient(localConfig);
    await client.get("/namespaces");

    expect(getAccessToken).toHaveBeenCalledTimes(1);
    expect(getIdToken).not.toHaveBeenCalled();
    const init = vi.mocked(fetch).mock.calls[0][1];
    expect(init?.headers).toMatchObject({
      Authorization: "Bearer access-token",
    });
  });

  it("keeps the same-origin /local-api prefix for the proxy", async () => {
    const client = renderClient(localConfig);
    await client.get("/namespaces/ns-1/ontologies");

    // The proxy strips /local-api; the client must not resolve it away.
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe(
      "/local-api/namespaces/ns-1/ontologies",
    );
  });

  it("reads the token on every request so a switch or renewal cannot reuse a stale bearer", async () => {
    getAccessToken
      .mockResolvedValueOnce("account-a")
      .mockResolvedValueOnce("account-b");
    const client = renderClient(localConfig);

    await client.get("/namespaces/a");
    await client.get("/namespaces/b");

    expect(getAccessToken).toHaveBeenCalledTimes(2);
    const first = vi.mocked(fetch).mock.calls[0][1]?.headers as Record<
      string,
      string
    >;
    const second = vi.mocked(fetch).mock.calls[1][1]?.headers as Record<
      string,
      string
    >;
    expect(first.Authorization).toBe("Bearer account-a");
    expect(second.Authorization).toBe("Bearer account-b");
  });

  it("uses the access token for raw text reads too", async () => {
    const client = renderClient(localConfig);
    await client.getText?.("/namespaces/ns-1/graph/download");

    expect(getAccessToken).toHaveBeenCalledTimes(1);
    expect(getIdToken).not.toHaveBeenCalled();
  });

  it("surfaces a 401 without falling back to the ID token", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: false,
      status: 401,
      headers: new Headers(),
      text: () => Promise.resolve(JSON.stringify({ message: "Invalid token" })),
    });
    const client = renderClient(localConfig);

    const error = await client.get("/namespaces").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    if (!(error instanceof ApiError)) throw new Error("unreachable");
    expect(error.status).toBe(401);
    expect(error.message).toBe("Invalid token");
    expect(getIdToken).not.toHaveBeenCalled();
  });

  it("keeps the modeled 403 wording on a cedar denial", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: false,
      status: 403,
      headers: new Headers(),
      text: () => Promise.resolve(JSON.stringify({ message: "Access denied" })),
    });
    const client = renderClient(localConfig);

    const error = await client
      .post("/namespaces/ns-1/local-model/revisions", {})
      .catch((e: unknown) => e);
    if (!(error instanceof ApiError)) throw new Error("expected an ApiError");
    expect(error.status).toBe(403);
    expect(error.code).toBe("FORBIDDEN");
    expect(error.message).toBe("Access denied");
  });

  it("surfaces a 503 unchanged so the UI does not report success", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: false,
      status: 503,
      headers: new Headers(),
      text: () =>
        Promise.resolve(JSON.stringify({ message: "Dependency unavailable" })),
    });
    const client = renderClient(localConfig);

    const error = await client
      .get("/namespaces/ns-1/graph/ontology-overview")
      .catch((e: unknown) => e);
    if (!(error instanceof ApiError)) throw new Error("expected an ApiError");
    expect(error.status).toBe(503);
    expect(error.message).toBe("Dependency unavailable");
  });

  it("leaves the AWS branch on the ID token", async () => {
    const client = renderClient(awsConfig);
    await client.get("/namespaces");

    expect(getIdToken).toHaveBeenCalledTimes(1);
    expect(getAccessToken).not.toHaveBeenCalled();
    const init = vi.mocked(fetch).mock.calls[0][1];
    expect(init?.headers).toMatchObject({ Authorization: "Bearer id-token" });
  });
});
