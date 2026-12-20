// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { defineConfig } from "@playwright/test";
import { fileURLToPath } from "node:url";

/**
 * Standalone Playwright configuration for the VS-AUTH-02 local OIDC
 * acceptance flow. It collects only `*.pw.ts` in this directory so the
 * regular browser suite and Vitest never pick these tests up, and it runs
 * against the loopback Keycloak realm plus the Python verify probe. No
 * trace, video or persistent screenshot is produced (evidence stays
 * sanitized); credentials arrive through the environment only.
 */

const keycloakIssuer =
  process.env.COA_VSAUTH02_ISSUER ?? "http://127.0.0.1:8081/realms/coa-local-test";
const probeBaseURL = process.env.COA_VSAUTH02_PROBE_URL ?? "http://127.0.0.1:8903";

// The web app is an ES module, so this config cannot rely on __dirname.
const testDir = fileURLToPath(new URL(".", import.meta.url));

export default defineConfig({
  testDir,
  testMatch: /.*\.pw\.ts/,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [["list"]],
  outputDir: "test-results/vs-auth-02",
  use: {
    baseURL: probeBaseURL,
    trace: "off",
    video: "off",
    screenshot: "off",
  },
  env: {
    COA_VSAUTH02_ISSUER: keycloakIssuer,
    COA_VSAUTH02_PROBE_URL: probeBaseURL,
  },
});
