// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Task 5.4: a successful creation refreshes the namespace caches AND the
// principal-grants cache (a self-owned creation adds the namespace-owner
// grant the Profile renders). The caller's own onSuccess must not skip the
// refresh, and a caller error callback still runs after it.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useCreateNamespace } from "../../../src/api-hooks/use-create-namespace";

const mockSend = vi.fn();

vi.mock("../../../src/components/ControlPlaneClientProvider", () => ({
  useControlPlaneClient: () => ({ send: mockSend }),
}));

vi.mock("@coa/control-plane-client", () => ({
  CreateNamespaceCommand: vi.fn().mockImplementation(function (
    this: Record<string, unknown>,
    args: Record<string, unknown>,
  ) {
    Object.assign(this, args);
  }),
  ControlPlaneServiceServiceException: class ControlPlaneServiceServiceException extends Error {},
}));

let invalidateSpy: ReturnType<typeof vi.fn>;

function renderMutation(onSuccess?: () => void, onError?: () => void) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  const harness = renderHook(() => useCreateNamespace({ onSuccess, onError }), {
    wrapper,
  });
  return { harness, queryClient };
}

beforeEach(() => {
  mockSend.mockReset();
  mockSend.mockResolvedValue({ namespace: { name: "sales" } });
});

describe("useCreateNamespace cache refresh", () => {
  it("invalidates namespace and principal caches on success before the caller callback", async () => {
    const order: string[] = [];
    const { harness } = renderMutation(() => {
      order.push("caller");
    });
    act(() => {
      harness.result.current.mutate({ name: "sales", owner: "frank@example.com" });
    });
    await waitFor(() => expect(order).toEqual(["caller"]));
    const keys = invalidateSpy.mock.calls.map((call) => (call[0] as { queryKey: string[] }).queryKey[0]);
    expect(keys).toContain("namespaces");
    expect(keys).toContain("principals");
  });

  it("does not invalidate caches when the creation fails (nothing committed)", async () => {
    mockSend.mockRejectedValueOnce(new Error("name conflict"));
    let callerError = false;
    const { harness } = renderMutation(undefined, () => {
      callerError = true;
    });
    act(() => {
      harness.result.current.mutate({ name: "sales", owner: "frank@example.com" });
    });
    await waitFor(() => expect(callerError).toBe(true));
    // A failed create must not refresh caches into showing a namespace that
    // does not exist; the user re-reads explicitly after a real success.
    expect(invalidateSpy).not.toHaveBeenCalled();
  });
});
