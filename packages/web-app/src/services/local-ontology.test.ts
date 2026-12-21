// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 tasks 5.2/5.4: the local service contract. These tests pin
 * the load-bearing wire details — Smithy field names, explicit clientToken on
 * every write, the conditional PUT carrying no COA credential, submit-only-
 * after-upload, and the 202-not-completed status handling.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ApiClient } from "@components/ApiClientProvider";
import {
  createLocalDeployment,
  createLocalRelease,
  createLocalRevision,
  getLocalIngestStatus,
  isTerminal,
  issueLocalUpload,
  newClientToken,
  putLocalObject,
  submitLocalIngest,
} from "./local-ontology";

function mockApi(): {
  api: ApiClient;
  post: ReturnType<typeof vi.fn>;
  get: ReturnType<typeof vi.fn>;
} {
  const post = vi.fn().mockResolvedValue({});
  const get = vi.fn().mockResolvedValue({});
  return {
    api: { get, post, put: vi.fn(), del: vi.fn() },
    post,
    get,
  };
}

function file(): File {
  return new File(["@prefix ex: <http://e/> ."], "model.ttl", {
    type: "text/turtle",
  });
}

describe("newClientToken", () => {
  it("never repeats, even without crypto.randomUUID", () => {
    const seen = new Set<string>();
    for (let i = 0; i < 50; i += 1) seen.add(newClientToken());
    expect(seen.size).toBe(50);
  });
});

describe("issueLocalUpload", () => {
  it("sends the canonical Smithy fields, not the cloud aliases", async () => {
    const { api, post } = mockApi();
    post.mockResolvedValue({ uploadUrl: "http://s3/put", s3Key: "k" });
    await issueLocalUpload(api, "ns-1", {
      filename: "order.ttl",
      contentType: "text/turtle",
      ontologyId: "urn:order",
      title: "Order",
    });

    expect(post).toHaveBeenCalledWith(
      "/namespaces/ns-1/ontologies/upload-url",
      {
        filename: "order.ttl",
        contentType: "text/turtle",
        ontologyId: "urn:order",
        title: "Order",
      },
    );
    const body = post.mock.calls[0][1] as Record<string, unknown>;
    expect(body).not.toHaveProperty("content_type");
  });
});

describe("putLocalObject", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: true, status: 200, statusText: "OK" }),
    );
  });
  afterEach(() => vi.unstubAllGlobals());

  it("uses a conditional PUT and never attaches a COA authorization", async () => {
    await putLocalObject("http://s3/put?sig=abc", file(), "text/turtle");
    const [url, init] = vi.mocked(fetch).mock.calls[0];
    expect(url).toBe("http://s3/put?sig=abc");
    expect(init?.method).toBe("PUT");
    const headers = init?.headers as Record<string, string>;
    expect(headers["If-None-Match"]).toBe("*");
    expect(headers["Content-Type"]).toBe("text/turtle");
    expect(headers.Authorization).toBeUndefined();
    expect(JSON.stringify(init?.headers)).not.toContain("Bearer");
  });

  it("throws on a rejected PUT so the caller does not submit", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: false,
      status: 412,
      statusText: "Precondition Failed",
    });
    await expect(
      putLocalObject("http://s3/put", file(), "text/turtle"),
    ).rejects.toThrow(/rejected \(412 Precondition Failed\)/);
  });

  it("throws on a network error so the caller does not submit", async () => {
    vi.mocked(fetch).mockRejectedValue(new Error("offline"));
    await expect(
      putLocalObject("http://s3/put", file(), "text/turtle"),
    ).rejects.toThrow(/before the object store responded/);
  });
});

describe("submitLocalIngest", () => {
  it("binds clientToken and returns a single trackable job", async () => {
    const { api, post } = mockApi();
    post.mockResolvedValue({
      result: { jobId: "job-1", ontologyId: "urn:order", status: "pending" },
    });
    const job = await submitLocalIngest(api, "ns-1", "urn:order", {
      s3Key: "staging/ns-1/u1/order.ttl",
      format: "turtle",
      title: "Order",
      clientToken: "tok-1",
    });

    expect(post).toHaveBeenCalledWith(
      "/namespaces/ns-1/ontologies/urn%3Aorder/ingest-from-s3",
      {
        s3Key: "staging/ns-1/u1/order.ttl",
        format: "turtle",
        title: "Order",
        ontologyType: "user_uploaded",
        clientToken: "tok-1",
      },
    );
    expect(job).toEqual({
      jobId: "job-1",
      ontologyId: "urn:order",
      status: "pending",
    });
    // A 202 is pending, not a completed registration.
    expect(isTerminal(job)).toBe(false);
  });
});

describe("getLocalIngestStatus", () => {
  it("preserves a persisted terminal failure without masking it", async () => {
    const { api, get } = mockApi();
    get.mockResolvedValue({
      result: {
        jobId: "job-1",
        ontologyId: "urn:order",
        status: "failed",
        error: "parse-error: line 3",
      },
    });
    const job = await getLocalIngestStatus(api, "ns-1", "urn:order", "job-1");
    expect(job.status).toBe("failed");
    expect(job.error).toBe("parse-error: line 3");
    expect(isTerminal(job)).toBe(true);
  });

  it("does not convert a 503 into a failed job (the API rejects)", async () => {
    const { api, get } = mockApi();
    get.mockRejectedValue(
      Object.assign(new Error("unavailable"), { status: 503 }),
    );
    await expect(
      getLocalIngestStatus(api, "ns-1", "urn:order", "job-1"),
    ).rejects.toMatchObject({ status: 503 });
  });
});

describe("local-model writes", () => {
  it("binds clientToken on a revision from a registration", async () => {
    const { api, post } = mockApi();
    await createLocalRevision(api, "ns-1", {
      registrationId: "reg-1",
      clientToken: "tok-rev",
    });
    expect(post).toHaveBeenCalledWith(
      "/namespaces/ns-1/local-model/revisions",
      {
        registrationId: "reg-1",
        clientToken: "tok-rev",
      },
    );
  });

  it("adds the base revision and key only for an explicit new revision", async () => {
    const { api, post } = mockApi();
    await createLocalRevision(api, "ns-1", {
      registrationId: "reg-1",
      clientToken: "tok-rev",
      baseRevisionId: "v1",
      s3Key: "staging/ns-1/u2/order.ttl",
    });
    expect(post.mock.calls[0][1]).toEqual({
      registrationId: "reg-1",
      clientToken: "tok-rev",
      baseRevisionId: "v1",
      s3Key: "staging/ns-1/u2/order.ttl",
    });
  });

  it("publishes exactly the confirmed revision set", async () => {
    const { api, post } = mockApi();
    await createLocalRelease(api, "ns-1", {
      revisionIds: ["order:v2", "customer:v1"],
      clientToken: "tok-rel",
    });
    expect(post).toHaveBeenCalledWith("/namespaces/ns-1/local-model/releases", {
      revisionIds: ["order:v2", "customer:v1"],
      clientToken: "tok-rel",
    });
  });

  it("deploys with the expected sequence as the compare-and-swap guard", async () => {
    const { api, post } = mockApi();
    await createLocalDeployment(api, "ns-1", {
      releaseId: "rel-1",
      expectedSeq: 3,
      clientToken: "tok-dep",
    });
    expect(post).toHaveBeenCalledWith(
      "/namespaces/ns-1/local-model/deployments",
      {
        releaseId: "rel-1",
        expectedSeq: 3,
        clientToken: "tok-dep",
      },
    );
  });
});
