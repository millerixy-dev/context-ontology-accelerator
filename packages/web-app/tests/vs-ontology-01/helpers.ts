// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Shared helpers for the VS-ONTOLOGY-01 browser acceptance (O01-O06).
 *
 * Every script drives the real local console against the local API adapter,
 * loopback Keycloak, real ExtendDB and the isolated vs-onto01 Fuseki slots.
 * Account names, namespaces and fixture files come from the environment or a
 * committed, sanitized fixture file — never from secrets in the repo.
 */
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import type { Page, Route } from "@playwright/test";

export {
  installNetworkAudit,
  installResponseAudit,
  loginThroughKeycloak,
  signOut,
} from "../vs-console-01/helpers";

/** The console is live only when a password is supplied for the test realm. */
export const ownerPassword = process.env.COA_ONTO01_OWNER_PASSWORD ?? "";
export const readerPassword = process.env.COA_ONTO01_READER_PASSWORD ?? "";
export const liveEnabled = ownerPassword !== "";

/** Rewrite the served runtime config so this browser session enables the
 *  local ontology extension. The launcher file on disk stays untouched. */
export function stubOntologyRuntimeConfig(page: Page, enabled = true): void {
  const rewrite = (route: Route) => {
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        localProfile: true,
        localNamespaceManagement: true,
        localOntology: enabled,
        region: "us-east-1",
        authority:
          process.env.COA_CONSOLE_ISSUER ??
          "http://127.0.0.1:8081/realms/coa-local-test",
        clientId: "coa-local-web",
        scope: "openid email profile",
        apiEndpoint: "/local-api",
        evaluatePanel: false,
      }),
    });
  };
  page.route("**/runtime-config.json", rewrite);
  page.route("**/runtime-config.local.json", rewrite);
}

export interface LocalApiResponse<T = unknown> {
  status: number;
  body: T;
}

/**
 * Call the same-origin local API with the browser's current Web access token.
 *
 * The token is read from the oidc-client-ts user store in the page, so no
 * credential is copied into the test process or logged. This is the direct-API
 * half of the browser acceptance: the caller can assert modeled 403/404/503
 * statuses that the UI intentionally converts into friendly messages.
 */
export async function localApi<T = unknown>(
  page: Page,
  method: "GET" | "POST" | "PUT" | "DELETE",
  path: string,
  body?: unknown,
): Promise<LocalApiResponse<T>> {
  return page.evaluate(
    async ({ method, path, body }) => {
      let token = "";
      for (const store of [window.sessionStorage, window.localStorage]) {
        for (const key of Object.keys(store)) {
          try {
            const user = JSON.parse(store.getItem(key) ?? "null");
            if (user && typeof user.access_token === "string") {
              token = user.access_token;
              break;
            }
          } catch {
            // Another oidc.user.* key can hold unrelated state; keep scanning.
          }
        }
        if (token) break;
      }
      if (!token) throw new Error("No Web access token in the browser session.");
      const headers: Record<string, string> = { Authorization: `Bearer ${token}` };
      if (body !== undefined) headers["Content-Type"] = "application/json";
      const response = await fetch(`/local-api${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      const text = await response.text();
      let parsed: unknown = null;
      if (text) {
        try {
          parsed = JSON.parse(text);
        } catch {
          parsed = text;
        }
      }
      return { status: response.status, body: parsed as T };
    },
    { method, path, body },
  );
}

export interface LocalUploadIssue {
  uploadUrl: string;
  s3Key: string;
  uploadId: string;
  ontologyId: string;
  format: string;
  expiresAt: string;
}

/** Issue a real upload capability through the same-origin local API. */
export async function issueLocalUpload(
  page: Page,
  namespace: string,
  input: { filename: string; contentType: string; ontologyId: string; title: string },
): Promise<LocalApiResponse<LocalUploadIssue>> {
  return localApi(
    page,
    "POST",
    `/namespaces/${encodeURIComponent(namespace)}/ontologies/upload-url`,
    input,
  );
}

/** Conditional PUT with no COA credential. The signature carries If-None-Match. */
export async function putLocalUpload(
  page: Page,
  uploadUrl: string,
  turtle: string,
  contentType = "text/turtle",
): Promise<number> {
  return page.evaluate(
    async ({ uploadUrl, turtle, contentType }) => {
      const response = await fetch(uploadUrl, {
        method: "PUT",
        headers: { "Content-Type": contentType, "If-None-Match": "*" },
        body: turtle,
      });
      return response.status;
    },
    { uploadUrl, turtle, contentType },
  );
}

export interface LocalIngestReceipt {
  jobId: string;
  ontologyId: string;
  status: string;
  error?: string | null;
}

/** Submit the staged object with an explicit clientToken for replay assertions. */
export async function submitLocalIngest(
  page: Page,
  namespace: string,
  ontologyId: string,
  input: {
    s3Key: string;
    format: string;
    title: string;
    clientToken: string;
  },
): Promise<LocalApiResponse<{ result: LocalIngestReceipt }>> {
  return localApi(
    page,
    "POST",
    `/namespaces/${encodeURIComponent(namespace)}/ontologies/${encodeURIComponent(ontologyId)}/ingest-from-s3`,
    {
      s3Key: input.s3Key,
      format: input.format,
      title: input.title,
      ontologyType: "user_uploaded",
      clientToken: input.clientToken,
    },
  );
}

const REPO_ROOT = fileURLToPath(new URL("../../../../", import.meta.url));
const MCP_LOGIN_SCRIPT = `${REPO_ROOT}scripts/vs-ontology-01/mcp_pkce.py`;
const MCP_URL =
  process.env.COA_ONTO01_MCP_URL ?? "http://127.0.0.1:8901/mcp";

let mcpAccessToken: string | null = null;

/** One real owner login for the independent local HTTP MCP client. */
function obtainMcpAccessToken(): string {
  if (mcpAccessToken) return mcpAccessToken;
  const output = execFileSync(
    process.env.UV_BIN ?? "uv",
    [
      "run",
      "--project",
      REPO_ROOT,
      "python",
      MCP_LOGIN_SCRIPT,
      "--user",
      process.env.COA_ONTO01_OWNER ?? "owner@example.com",
    ],
    {
      encoding: "utf8",
      env: {
        ...process.env,
        COA_MCP_LOGIN_PASSWORD: ownerPassword,
      },
      stdio: ["ignore", "pipe", "pipe"],
      maxBuffer: 1024 * 1024,
    },
  );
  let parsed: { access_token?: string };
  try {
    parsed = JSON.parse(output) as { access_token?: string };
  } catch {
    throw new Error("MCP login helper returned a malformed response.");
  }
  if (!parsed.access_token) {
    throw new Error("MCP login helper returned no access token.");
  }
  mcpAccessToken = parsed.access_token;
  return mcpAccessToken;
}

export interface McpDescribeSchemaResult {
  httpStatus: number;
  correlationId: string;
  isError: boolean;
  code: string | null;
  state: string | null;
  ontologyVersion: string | null;
  classes: {
    iri: string;
    label: string | null;
    properties: string[];
  }[];
  properties: string[];
}

function propertyNames(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value
    .map((item) => {
      const uri =
        typeof item === "string"
          ? item
          : item && typeof item === "object"
            ? String(
                (item as { uri?: unknown; label?: unknown }).uri ??
                  (item as { uri?: unknown; label?: unknown }).label ??
                  "",
              )
            : "";
      return uri.split(/[#/]/).pop() ?? uri;
    })
    .filter(Boolean);
}

/**
 * Call the independent HTTP MCP with the same owner subject and a real
 * `coa-local-mcp` access token. Only the modeled discovery payload is returned.
 */
export async function mcpDescribeSchema(
  namespace: string,
  requestId: number,
): Promise<McpDescribeSchemaResult> {
  const response = await fetch(MCP_URL, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${obtainMcpAccessToken()}`,
      Accept: "application/json, text/event-stream",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: requestId,
      method: "tools/call",
      params: {
        name: "describe_schema",
        arguments: {
          namespaceId: namespace,
          includeProperties: true,
        },
      },
    }),
  });
  const body = (await response.json()) as {
    result?: {
      isError?: boolean;
      structuredContent?: {
        result?: Record<string, unknown>;
      };
    };
  };
  const payload = body.result?.structuredContent?.result ?? {};
  const classes = Array.isArray(payload.classes)
    ? (payload.classes as Record<string, unknown>[]).map((item) => ({
        iri: String(item.iri ?? ""),
        label: typeof item.label === "string" ? item.label : null,
        properties: propertyNames(item.properties),
      }))
    : [];
  return {
    httpStatus: response.status,
    correlationId: response.headers.get("x-coa-correlation-id") ?? "",
    isError: body.result?.isError === true,
    code: typeof payload.code === "string" ? payload.code : null,
    state: typeof payload.state === "string" ? payload.state : null,
    ontologyVersion:
      typeof payload.ontologyVersion === "string"
        ? payload.ontologyVersion
        : null,
    classes,
    properties: [...new Set(classes.flatMap((item) => item.properties))].sort(),
  };
}

