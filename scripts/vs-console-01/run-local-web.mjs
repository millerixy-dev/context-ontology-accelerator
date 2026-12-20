#!/usr/bin/env node
// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Local console launcher (VS-CONSOLE-01): start the native Vite dev server
// with the local-profile config. Port pre-checks report occupied ports and
// stop without terminating existing processes; the local runtime config is
// validated before anything binds. No AWS or preview fallback.

import { spawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

const WEB_PORT = Number(process.env.COA_LOCAL_WEB_PORT ?? 8911);
const API_PORT = Number(process.env.COA_LOCAL_API_PORT ?? 8912);
const PACKAGE_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../packages/web-app");
const CONFIG_FILE = path.join(PACKAGE_DIR, "runtime-config.local.json");

function isPortOccupied(port) {
  return new Promise((resolve) => {
    const socket = net.connect({ host: "127.0.0.1", port, timeout: 800 });
    socket.once("connect", () => {
      socket.destroy();
      resolve(true);
    });
    socket.once("timeout", () => {
      socket.destroy();
      resolve(false);
    });
    socket.once("error", () => resolve(false));
  });
}

async function main() {
  if (!existsSync(CONFIG_FILE)) {
    console.error(
      `[local-console] ${CONFIG_FILE} is missing. Copy runtime-config.local.example.json and adjust it — the launcher does not fall back to cloud or preview.`,
    );
    process.exit(1);
  }
  const config = JSON.parse(readFileSync(CONFIG_FILE, "utf-8"));
  if (config.localProfile !== true || config.apiEndpoint !== "/local-api") {
    console.error("[local-console] runtime-config.local.json must set localProfile=true and apiEndpoint='/local-api'.");
    process.exit(1);
  }

  for (const [name, port] of [
    ["web", WEB_PORT],
    ["api", API_PORT],
  ]) {
    if (await isPortOccupied(port)) {
      console.error(
        `[local-console] port ${port} (${name}) is already in use. Stop the existing process or set COA_LOCAL_${name === "web" ? "WEB" : "API"}_PORT; this launcher never terminates another process.`,
      );
      process.exit(1);
    }
  }

  console.error(`[local-console] starting native console on http://127.0.0.1:${WEB_PORT}`);
  const child = spawn(
    "pnpm",
    ["exec", "vite", "--config", "vite.local.ts", "--port", String(WEB_PORT), "--strictPort"],
    { cwd: PACKAGE_DIR, stdio: "inherit" },
  );
  child.on("exit", (code) => process.exit(code ?? 0));
}

main().catch((error) => {
  console.error(`[local-console] ${(error?.message ?? error)}`);
  process.exit(1);
});
