// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * vs-native-namespace-identity standalone Playwright configuration.
 *
 * Drives the UNMODIFIED native console served by the default vite dev server
 * (no localProfile) against the loopback Keycloak realm, the ApiGatewayEventAdapter
 * entry (:8337) with control-plane routes enabled and the private namespace
 * compat listener (:8338). Credentials come from the environment only.
 *
 * Verify the collected set without running the (live-environment) scripts:
 *   pnpm --filter coa-web-app exec playwright test -c tests/vs-native-namespace-identity --list
 */
import { defineConfig } from "@playwright/test";
import { fileURLToPath } from "node:url";

const consoleBaseURL = process.env.COA_NNI_CONSOLE_URL ?? "http://localhost:5173";

const testDir = fileURLToPath(new URL(".", import.meta.url));

export default defineConfig({
  testDir,
  testMatch: /.*\.spec\.ts/,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  reporter: [["list"]],
  outputDir: "test-results/vs-native-namespace-identity",
  use: {
    baseURL: consoleBaseURL,
    trace: "off",
    video: "off",
    screenshot: "off",
  },
  env: {
    COA_NNI_CONSOLE_URL: consoleBaseURL,
  },
});
