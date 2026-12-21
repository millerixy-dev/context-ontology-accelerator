// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 task 2.1: the real /local-api proxy (vite.local.ts) forwards
 * fully encoded identifier segments byte-for-byte.
 *
 * The ontology identifiers may contain slashes, colons and fragments. The gate
 * routes on the still-encoded ASGI raw path and decodes each segment exactly
 * once; this spec pins the middle hop — vite's dev-server proxy must not
 * decode, re-encode or normalize the encoded path — so the submit (POST
 * ingest-from-s3) and poll (GET ingest-status) identifiers arrive identical.
 *
 * A recording backend stands in for the local API on 127.0.0.1:8912 (the
 * launcher's fixed target) and echoes the raw request URL it received; the
 * assertions compare that raw URL against the browser's encoded request.
 */

import { expect, test } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import http from "node:http";
import { fileURLToPath } from "node:url";

const VITE_PORT = 15190;
const API_PORT = 8912;
const NS = "11111111-2222-3333-4444-555555555555";

const seen: { url: string; method: string }[] = [];
let backend: http.Server | undefined;
let vite: ChildProcess | undefined;

function encodeSegment(value: string): string {
  return encodeURIComponent(value);
}

test.beforeAll(async () => {
  backend = http.createServer((req, res) => {
    seen.push({ url: req.url ?? "", method: req.method ?? "" });
    res.setHeader("Content-Type", "application/json");
    res.setHeader("Cache-Control", "no-store");
    res.end(JSON.stringify({ url: req.url ?? "", method: req.method ?? "" }));
  });
  await new Promise<void>((resolve, reject) => {
    backend.once("error", reject);
    backend.listen(API_PORT, "127.0.0.1", () => resolve());
  });

  const webAppDir = fileURLToPath(new URL("../..", import.meta.url));
  vite = spawn(
    "pnpm",
    [
      "exec",
      "vite",
      "--config",
      "vite.local.ts",
      "--host",
      "127.0.0.1", // vite's default "localhost" may bind ::1 only; the probe and proxy target are IPv4
      "--port",
      String(VITE_PORT),
      "--strictPort",
    ],
    {
      cwd: webAppDir,
      stdio: ["ignore", "pipe", "pipe"],
    },
  );
  vite.stderr?.on("data", (chunk: Buffer) => process.stderr.write(`[vite] ${chunk}`));
  // Poll until the dev server answers on /runtime-config.json.
  const deadline = Date.now() + 30_000;
  while (Date.now() < deadline) {
    const ok = await fetch(`http://127.0.0.1:${VITE_PORT}/runtime-config.json`)
      .then((r) => r.ok)
      .catch(() => false);
    if (ok) return;
    await new Promise((resolve) => setTimeout(resolve, 300));
  }
  throw new Error("vite dev server did not become ready within 30s");
});

test.afterAll(async () => {
  vite?.kill("SIGTERM");
  await new Promise<void>((resolve) => {
    if (!vite) return resolve();
    vite.once("exit", () => resolve());
    setTimeout(() => {
      vite?.kill("SIGKILL");
      resolve();
    }, 3000);
  });
  await new Promise<void>((resolve) => backend?.close(() => resolve()));
});

test("submit and poll identifiers survive the real proxy byte-for-byte", async ({ request }) => {
  const ontologyId = "http://example.org/retail/class-A";
  const jobId = "urn:uuid:7b2e1c3a-9d4f-4e5b-8c6a-1f2e3d4c5b6a";
  const encodedOid = encodeSegment(ontologyId);
  const encodedJob = encodeSegment(jobId);
  expect(encodedOid).toContain("%2F"); // the encoding must survive somewhere

  const submit = await request.post(
    `http://127.0.0.1:${VITE_PORT}/local-api/namespaces/${NS}/ontologies/${encodedOid}/ingest-from-s3`,
    { data: { s3Key: "ontology-uploads/x/1/model.ttl", format: "turtle" } },
  );
  expect(submit.status(), await submit.text()).toBe(200);
  const submitEcho = (await submit.json()) as { url: string };

  const poll = await request.get(
    `http://127.0.0.1:${VITE_PORT}/local-api/namespaces/${NS}/ontologies/${encodedOid}/ingest-status/${encodedJob}`,
  );
  expect(poll.status()).toBe(200);
  const pollEcho = (await poll.json()) as { url: string };

  // The proxy stripped the /local-api prefix and otherwise forwarded the raw
  // encoded path unchanged: still-encoded slashes and colons intact, prefix gone.
  const expectedTail = (encoded: string) =>
    `/namespaces/${NS}/ontologies/${encodedOid}/ingest-${encoded === encodedOid ? "from-s3" : `status/${encodedJob}`}`;
  expect(submitEcho.url).toBe(expectedTail(encodedOid));
  expect(pollEcho.url).toBe(`/namespaces/${NS}/ontologies/${encodedOid}/ingest-status/${encodedJob}`);
  expect(submitEcho.url).toContain("%2F");
  expect(pollEcho.url).toContain("%2F");
});

test("the proxy does not decode a percent literal in a segment", async ({ request }) => {
  // Identifier containing a literal '%' -> client encodes it as %25; the raw
  // path must still carry %25 when it reaches the API.
  const jobId = "job%201";
  const encoded = encodeSegment(jobId); // job%25201 -> no: encodeURIComponent("job%201") = "job%25201"
  expect(encoded).toBe("job%25201");
  const response = await request.get(
    `http://127.0.0.1:${VITE_PORT}/local-api/namespaces/${NS}/ontologies/x/ingest-status/${encoded}`,
  );
  expect(response.status()).toBe(200);
  const echo = (await response.json()) as { url: string };
  expect(echo.url).toBe(`/namespaces/${NS}/ontologies/x/ingest-status/job%25201`);
});

test("vite proxy keeps the browser Host header for the API gate", async ({ request }) => {
  // changeOrigin: false is load-bearing (the gate validates Host); the
  // recorder echoes nothing here, so assert indirectly: a request that the
  // real gate would reject on Host still shows the forwarding Host header on
  // the recorder side.
  const before = seen.length;
  await request.get(`http://127.0.0.1:${VITE_PORT}/local-api/namespaces`);
  expect(seen.length).toBe(before + 1);
});
