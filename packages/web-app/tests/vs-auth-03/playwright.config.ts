// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { defineConfig } from "@playwright/test";
import { fileURLToPath } from "node:url";

/**
 * Standalone Playwright configuration for the VS-AUTH-03 dual-platform local
 * OIDC acceptance. It collects only `*.pw.ts` in this directory so the regular
 * browser suite and Vitest never pick these tests up, and it runs against the
 * loopback Keycloak realm, the loopback Casdoor issuer and the Python verify
 * probe started by `scripts/vs-auth-03/acceptance/run_matrix.py --serve`.
 * No trace, video or persistent screenshot is produced (evidence stays
 * sanitized); credentials arrive through the environment only.
 */

const probeBaseURL =
  process.env.COA_VSAUTH03_PROBE_URL ?? "http://127.0.0.1:8932";
const casdoorCa =
  process.env.COA_VSAUTH03_CASDOOR_CA ??
  `${process.env.HOME}/.coa-vs-auth03-casdoor/ca.pem`;

// Node-side discovery, token and JWKS requests must trust the fixture CA that
// signed the Casdoor issuer certificate. Workers inherit this environment
// before their own start-up, which is when Node reads the variable.
process.env.NODE_EXTRA_CA_CERTS ??= casdoorCa;

// The web app is an ES module, so this config cannot rely on __dirname.
const testDir = fileURLToPath(new URL(".", import.meta.url));

export default defineConfig({
  testDir,
  testMatch: /.*\.pw\.ts/,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  reporter: [["list"]],
  outputDir: "test-results/vs-auth-03",
  use: {
    baseURL: probeBaseURL,
    trace: "off",
    video: "off",
    screenshot: "off",
  },
});
