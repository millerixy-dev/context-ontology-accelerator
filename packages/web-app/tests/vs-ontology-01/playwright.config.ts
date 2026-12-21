// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 standalone Playwright configuration (task 5.5).
 *
 * Collects only this directory's `*.spec.ts` files, so neither the regular
 * browser suite nor Vitest picks them up. The O01-O06 scripts drive the real
 * console served by the local launcher (vite.local.ts) against the loopback
 * Keycloak realm and local API adapter. Credentials and endpoints come from
 * the environment only; nothing sensitive is stored in the repo.
 *
 * Verify the collected set without running the (live-environment) scripts:
 *   pnpm --filter coa-web-app exec playwright test -c tests/vs-ontology-01 --list
 */
import { defineConfig } from "@playwright/test";
import { fileURLToPath } from "node:url";

const consoleBaseURL = process.env.COA_CONSOLE_URL ?? "http://127.0.0.1:8911";
const keycloakIssuer =
  process.env.COA_CONSOLE_ISSUER ?? "http://127.0.0.1:8081/realms/coa-local-test";
const objectStoreOrigin =
  process.env.COA_OBJECT_STORE_ORIGIN ?? "http://127.0.0.1:18333";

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
  outputDir: "test-results/vs-ontology-01",
  use: {
    baseURL: consoleBaseURL,
    trace: "off",
    video: "off",
    screenshot: "off",
  },
  env: {
    COA_CONSOLE_URL: consoleBaseURL,
    COA_CONSOLE_ISSUER: keycloakIssuer,
    COA_OBJECT_STORE_ORIGIN: objectStoreOrigin,
  },
});
