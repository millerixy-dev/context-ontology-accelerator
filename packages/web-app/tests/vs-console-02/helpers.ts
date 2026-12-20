// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Shared helpers for the VS-CONSOLE-02 management acceptance: reuse the
 * VS-CONSOLE-01 login/audit harness and add the runtime-config fixture that
 * toggles the management extension per test.
 */

import type { Page, Route } from "@playwright/test";

export {
  installNetworkAudit,
  installResponseAudit,
  loginThroughKeycloak,
  signOut,
} from "../vs-console-01/helpers";

/**
 * Rewrite the served runtime config so the console starts with (or without)
 * the Namespace management extension. The launcher's own config file stays
 * untouched; only this browser session sees the rewrite.
 */
export function stubRuntimeConfig(
  page: Page,
  management: boolean,
): void {
  const rewrite = (route: Route) => {
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        localProfile: true,
        localNamespaceManagement: management,
        region: "us-east-1",
        authority: process.env.COA_CONSOLE_ISSUER ?? "http://127.0.0.1:8081/realms/coa-local-test",
        clientId: "coa-local-web",
        scope: "openid email profile",
        apiEndpoint: "/local-api",
        evaluatePanel: false,
      }),
    });
  };
  page.route("**/runtime-config.json", rewrite);
  // The launcher also serves the example file for the local runtime config;
  // cover both spellings so either loader path sees the same values.
  page.route("**/runtime-config.local.json", rewrite);
}
