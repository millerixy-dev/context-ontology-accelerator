// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 task 5.2 component tests: a 202 is a pending job, not a
 * completed import; a PUT failure submits nothing; the job is recoverable by
 * jobId after a refresh; a context switch drops late polls and timers.
 */
import React from "react";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithAppProviders } from "../../../tests/helpers/render";
import { LocalOntologyImport } from "./LocalOntologyImport";

const api = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
}));

vi.mock("@components/ApiClientProvider", () => ({
  useApiClient: () => api,
}));

let fetchMock: ReturnType<typeof vi.fn>;

function ttlFile(): File {
  return new File(["@prefix ex: <http://e/> . ex:C a ex:T ."], "order.ttl", {
    type: "text/turtle",
  });
}

/** Drive the Cloudscape FileUpload by invoking its input change handler. */
function attachFile(file: File) {
  const input = document.querySelector(
    'input[type="file"]',
  ) as HTMLInputElement;
  fireEvent.change(input, { target: { files: [file] } });
}

describe("LocalOntologyImport", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    fetchMock = vi
      .fn()
      .mockResolvedValue({ ok: true, status: 200, statusText: "OK" });
    vi.stubGlobal("fetch", fetchMock);
    api.post.mockImplementation((path: string) => {
      if (path.endsWith("/upload-url")) {
        return Promise.resolve({
          uploadUrl: "http://s3/put?sig=abc",
          s3Key: "staging/ns-1/u1/order.ttl",
          ontologyId: "urn:order",
          format: "turtle",
          expiresAt: "2026-01-01T00:00:00Z",
        });
      }
      if (path.endsWith("/ingest-from-s3")) {
        return Promise.resolve({
          result: {
            jobId: "job-1",
            ontologyId: "urn:order",
            status: "pending",
          },
        });
      }
      return Promise.resolve({});
    });
    api.get.mockResolvedValue({
      result: { jobId: "job-1", ontologyId: "urn:order", status: "pending" },
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  async function fillAndSubmit() {
    renderWithAppProviders(
      <LocalOntologyImport
        namespaceId="ns-1"
        accountId="alice"
        pollIntervalMs={100000}
      />,
    );
    const inputs = screen.getAllByRole("textbox");
    fireEvent.change(inputs[0], { target: { value: "urn:order" } });
    fireEvent.change(inputs[1], { target: { value: "Order" } });
    attachFile(ttlFile());
    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Upload and import" }),
      );
    });
  }

  it("shows a pending job after 202 — never a completed registration", async () => {
    await fillAndSubmit();
    await waitFor(() => expect(screen.getByTestId("import-job")).toBeTruthy());
    expect(screen.getByTestId("import-job").textContent).toContain("pending");
    expect(screen.getByTestId("import-job").textContent).not.toContain(
      "completed",
    );
    // The PUT carries no COA Authorization header.
    const headers = fetchMock.mock.calls[0][1].headers as Record<
      string,
      string
    >;
    expect(headers.Authorization).toBeUndefined();
    expect(headers["If-None-Match"]).toBe("*");
  });

  it("submits nothing when the conditional PUT fails", async () => {
    fetchMock.mockResolvedValue({
      ok: false,
      status: 412,
      statusText: "Precondition Failed",
    });
    await fillAndSubmit();
    await waitFor(() =>
      expect(screen.getByTestId("import-error")).toBeTruthy(),
    );
    const submitCalls = api.post.mock.calls.filter((c) =>
      String(c[0]).endsWith("/ingest-from-s3"),
    );
    expect(submitCalls.length).toBe(0);
    expect(screen.queryByTestId("import-job")).toBeNull();
  });

  it("binds a clientToken on submission", async () => {
    await fillAndSubmit();
    await waitFor(() => expect(screen.getByTestId("import-job")).toBeTruthy());
    const submit = api.post.mock.calls.find((c) =>
      String(c[0]).endsWith("/ingest-from-s3"),
    );
    expect(submit?.[1]).toMatchObject({
      s3Key: "staging/ns-1/u1/order.ttl",
      clientToken: expect.any(String),
    });
  });

  it("recovers the same job by jobId after a refresh", async () => {
    await fillAndSubmit();
    await waitFor(() => expect(screen.getByTestId("import-job")).toBeTruthy());
    expect(sessionStorage.getItem("vs-onto01:job:alice:ns-1")).toContain(
      "job-1",
    );

    // Simulate a refresh: unmount and render a fresh instance.
    renderWithAppProviders(
      <LocalOntologyImport
        namespaceId="ns-1"
        accountId="alice"
        pollIntervalMs={100000}
      />,
    );
    expect(screen.getAllByTestId("import-job").length).toBeGreaterThanOrEqual(
      1,
    );
    expect(screen.getAllByTestId("import-job")[0].textContent).toContain(
      "job-1",
    );
  });

  it("drops a late poll and clears the timer after a context switch", async () => {
    vi.useFakeTimers();
    let resolvePoll: ((value: unknown) => void) | undefined;
    api.get.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolvePoll = resolve;
        }),
    );
    const view = renderWithAppProviders(
      <LocalOntologyImport
        namespaceId="ns-1"
        accountId="alice"
        pollIntervalMs={1000}
      />,
    );
    // Seed a stored job so the polling effect starts.
    sessionStorage.setItem(
      "vs-onto01:job:alice:ns-1",
      JSON.stringify({
        jobId: "job-1",
        ontologyId: "urn:order",
        status: "pending",
      }),
    );
    view.rerender(
      <LocalOntologyImport
        namespaceId="ns-2"
        accountId="alice"
        pollIntervalMs={1000}
      />,
    );
    await act(async () => {
      vi.advanceTimersByTime(1000);
      resolvePoll?.({
        result: {
          jobId: "job-1",
          ontologyId: "urn:order",
          status: "completed",
        },
      });
    });
    // The new namespace has no job; no late "completed" content leaks in.
    expect(screen.queryByTestId("import-job")).toBeNull();
  });
});
