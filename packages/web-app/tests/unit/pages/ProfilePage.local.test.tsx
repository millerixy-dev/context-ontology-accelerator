// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Local console mode behaviors of the Profile page (VS-CONSOLE-01, design §5):
// a failed listing must never read as an empty account, a failed role detail
// shows the server's sentence with a retry instead of a fabricated
// description, and the query cache is scoped to the session so an account
// switch can never render another user's data.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ProfilePage } from "../../../src/pages/ProfilePage";

const mockUseUser = vi.fn();
const mockUseListPrincipalGrants = vi.fn();
const mockUseListPlatformRoles = vi.fn();
const mockUseCurrentNamespace = vi.fn();
const mockSend = vi.fn();

vi.mock("../../../src/auth", () => ({
  useUser: () => mockUseUser(),
}));

vi.mock("../../../src/api-hooks", () => ({
  useListPrincipalGrants: (sessionId?: string) => mockUseListPrincipalGrants(sessionId),
  useListPlatformRoles: (sessionId?: string) => mockUseListPlatformRoles(sessionId),
}));

vi.mock("../../../src/components/NamespaceProvider", () => ({
  useCurrentNamespace: () => mockUseCurrentNamespace(),
}));

vi.mock("../../../src/components/ControlPlaneClientProvider", () => ({
  useControlPlaneClient: () => ({ send: mockSend }),
}));

vi.mock("@coa/control-plane-client", () => ({
  GetNamespaceRoleCommand: vi.fn().mockImplementation(function (this: Record<string, unknown>, args: Record<string, unknown>) {
    Object.assign(this, args);
  }),
}));

vi.mock("../../../src/components/RuntimeContext", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  localProfileEnabled: () => true,
}));

const entitledGrants = [
  {
    grantId: "g1",
    namespaceId: "11111111-1111-4111-8111-111111111111",
    principalType: "Group",
    principalId: "retail-stewards",
    role: "data-steward",
    grantedAt: "2026-12-20T00:00:00Z",
    grantedBy: "coa-auth",
  },
];

function renderProfile() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <ProfilePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function entitledSession() {
  mockUseUser.mockReturnValue({
    user: { userid: "multi", name: "multi", email: "multi@example.com", groups: [] },
    logout: vi.fn(),
  });
  mockUseListPrincipalGrants.mockReturnValue({
    data: { grants: entitledGrants },
    isLoading: false,
    error: null,
    isFetching: false,
  });
  mockUseListPlatformRoles.mockReturnValue({
    data: { roles: [{ roleId: "data-steward", name: "data-steward", scope: "PLATFORM", isBuiltIn: true }] },
    isLoading: false,
    error: null,
    isFetching: false,
  });
  mockUseCurrentNamespace.mockReturnValue({
    namespaces: [
      {
        namespaceId: "11111111-1111-4111-8111-111111111111",
        name: "retail",
        displayName: "Retail Sales",
        status: "ACTIVE",
        sourceCount: 0,
      },
    ],
    isLoading: false,
    listError: undefined,
  });
}

describe("ProfilePage local mode", () => {
  beforeEach(() => {
    mockSend.mockReset();
    entitledSession();
  });

  it("hides stale rows and shows the error when the grants listing fails", () => {
    mockUseListPrincipalGrants.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error("The authorization records are not readable right now."),
      isFetching: false,
    });
    renderProfile();
    expect(screen.getByText("The authorization records are not readable right now.")).toBeVisible();
    expect(screen.queryByText("data-steward")).toBeNull();
    expect(screen.getByText("Roles could not be loaded.")).toBeVisible();
    expect(screen.queryByText("No roles assigned.")).toBeNull();
  });

  it("hides the namespace table and shows the error when the listing fails", async () => {
    mockUseCurrentNamespace.mockReturnValue({
      namespaces: [],
      isLoading: false,
      listError: new Error("A namespace record is unreadable."),
    });
    renderProfile();
    await userEvent.click(screen.getByRole("tab", { name: /namespaces/i }));
    expect(screen.getByText("A namespace record is unreadable.")).toBeVisible();
    expect(screen.queryByText("Retail Sales")).toBeNull();
  });

  it("shows the server's sentence and a retry for a failed role detail, never a fabricated description", async () => {
    mockSend.mockRejectedValueOnce(new Error("Access denied for this namespace."));
    renderProfile();
    await userEvent.click(screen.getByText("data-steward"));
    await waitFor(() => {
      expect(screen.getByText("Access denied for this namespace.")).toBeVisible();
    });
    // The modal is driven by the error state; the platform catalog match must
    // not leak a fabricated description into a domain-role request.
    expect(screen.queryByText("ロール詳細")).toBeNull();
    expect(screen.getByRole("button", { name: "Retry" })).toBeVisible();
  });

  it("renders the domain role detail and validates the role id on success", async () => {
    mockSend.mockResolvedValueOnce({
      role: { roleId: "data-steward", name: "data-steward", scope: "NAMESPACE", isBuiltIn: true },
    });
    renderProfile();
    await userEvent.click(screen.getByText("data-steward"));
    await waitFor(() => {
      expect(screen.getByText("NAMESPACE")).toBeVisible();
    });
    const [command] = mockSend.mock.calls[0];
    expect(command.namespaceId).toBe("11111111-1111-4111-8111-111111111111");
    expect(command.roleId).toBe("data-steward");
  });

  it("scopes the queries to the session passed to the hooks", () => {
    renderProfile();
    expect(mockUseListPrincipalGrants).toHaveBeenCalledWith("multi");
    expect(mockUseListPlatformRoles).toHaveBeenCalledWith("multi");
  });
});
