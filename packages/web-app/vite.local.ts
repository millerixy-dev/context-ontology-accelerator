// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Local console launcher config (VS-CONSOLE-01).
//
// This file is ONLY loaded by the local launcher (`pnpm --filter coa-web-app
// exec vite --config vite.local.ts`). The default `vite.config.ts` — and with
// it every cloud deployment — is untouched. The launcher reads a separate
// `runtime-config.local.json` next to this file, refuses to start when it is
// missing or points at an unexpected source, serves it at `/runtime-config.json`,
// and forwards the same-origin `/local-api` prefix to the local API adapter on
// 127.0.0.1:8912 with the prefix stripped. No fallback to AWS or preview exists.

import { defineConfig, mergeConfig, type ViteDevServer } from "vite";
import { readFileSync } from "node:fs";
import baseConfig from "./vite.config";

const LOCAL_API_TARGET = "http://127.0.0.1:8912";
const CONFIG_FILE = new URL("./runtime-config.local.json", import.meta.url);

interface LocalRuntimeConfig {
  localProfile?: boolean;
  apiEndpoint?: string;
  authority?: string;
  clientId?: string;
  region?: string;
  scope?: string;
  [key: string]: unknown;
}

function loadLocalConfig(): LocalRuntimeConfig {
  let raw: string;
  try {
    raw = readFileSync(CONFIG_FILE, "utf-8");
  } catch {
    throw new Error(
      "runtime-config.local.json is missing next to vite.local.ts. Provide the local launcher configuration instead of falling back to AWS or preview.",
    );
  }
  const config = JSON.parse(raw) as LocalRuntimeConfig;
  if (config.localProfile !== true) {
    throw new Error("runtime-config.local.json must set localProfile=true.");
  }
  if (config.apiEndpoint !== "/local-api") {
    throw new Error(
      "runtime-config.local.json must point apiEndpoint at the same-origin /local-api prefix.",
    );
  }
  const authority = new URL(config.authority ?? "");
  if (
    authority.protocol !== "http:" ||
    !["127.0.0.1", "::1", "localhost"].includes(authority.hostname)
  ) {
    throw new Error(
      "runtime-config.local.json must name a loopback http authority.",
    );
  }
  if (!config.clientId || !config.region) {
    throw new Error("runtime-config.local.json must set clientId and region.");
  }
  return config;
}

let localConfig: LocalRuntimeConfig;
try {
  localConfig = loadLocalConfig();
} catch (error) {
  console.error(`[local-console] ${(error as Error).message}`);
  process.exit(1);
}

function runtimeConfigMiddleware(server: ViteDevServer): void {
  server.middlewares.use("/runtime-config.json", (_req, res) => {
    res.setHeader("Content-Type", "application/json");
    res.setHeader("Cache-Control", "no-store");
    res.end(JSON.stringify(localConfig));
  });
}

export default mergeConfig(
  baseConfig,
  defineConfig({
    server: {
      proxy: {
        "/local-api": {
          target: LOCAL_API_TARGET,
          // Keep the browser's Host header (the local API validates it) and
          // strip the /local-api prefix the adapter does not serve.
          changeOrigin: false,
          rewrite: (path) => path.replace(/^\/local-api/, ""),
        },
      },
    },
    plugins: [
      {
        name: "coa-local-profile-config",
        configureServer: runtimeConfigMiddleware,
      },
    ],
  }),
);
