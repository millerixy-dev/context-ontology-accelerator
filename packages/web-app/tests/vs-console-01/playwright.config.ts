// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { defineConfig } from "@playwright/test";
import { fileURLToPath } from "node:url";

/**
 * Standalone Playwright configuration for the VS-CONSOLE-01 native console
 * acceptance (P01-P04). It collects only `*.pw.ts` in this directory so the
 * regular browser suite and Vitest never pick these tests up, and it drives
 * the real console served by the local launcher (vite.local.ts on 8911)
 * against the loopback Keycloak realm and the local API adapter on 8912.
 * No trace, video or persistent screenshot is produced (evidence stays
 * sanitized); credentials arrive through the environment only.
 */

const consoleBaseURL = process.env.COA_CONSOLE_URL ?? "http://127.0.0.1:8911";
const keycloakIssuer =
  process.env.COA_CONSOLE_ISSUER ?? "http://127.0.0.1:8081/realms/coa-local-test";

const testDir = fileURLToPath(new URL(".", import.meta.url));

export default defineConfig({
  testDir,
  testMatch: /.*\.pw\.ts/,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  reporter: [["list"]],
  outputDir: "test-results/vs-console-01",
  use: {
    baseURL: consoleBaseURL,
    trace: "off",
    video: "off",
    screenshot: "off",
  },
  env: {
    COA_CONSOLE_URL: consoleBaseURL,
    COA_CONSOLE_ISSUER: keycloakIssuer,
  },
});
