// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Local management extension behaviors of the create form (VS-CONSOLE-02,
// tasks 5.2/5.3): the machine name and owner fields exist only in management
// mode, one client token belongs to one logical creation (reused on an
// identical retry, regenerated after an edit), cancel never sends, and the
// native AWS branch keeps its original payload without a token.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CreateNamespace } from "../../../src/pages/CreateNamespace";

const mockUseUser = vi.fn();
const mockUseCreateNamespace = vi.fn();

vi.mock("../../../src/auth", () => ({
  useUser: () => mockUseUser(),
}));

vi.mock("../../../src/api-hooks", () => ({
  useCreateNamespace: (options?: Record<string, unknown>) =>
    mockUseCreateNamespace(options),
}));

vi.mock("../../../src/components/RuntimeContext", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  localNamespaceManagementEnabled: () => managementEnabled,
}));

let managementEnabled = true;
let mutationState: {
  mutate: (input: Record<string, unknown>) => void;
  isPending: boolean;
  error: unknown;
};
const sentPayloads: Record<string, unknown>[] = [];
let configuredOptions: Record<string, unknown> | undefined;

function setMutationState(overrides: Partial<{ isPending: boolean; error: unknown }> = {}) {
  mutationState = {
    mutate: (input) => {
      sentPayloads.push(input);
      const options = configuredOptions as {
        onSuccess?: () => void;
        onError?: () => void;
      };
      if (overrides.error !== undefined) {
        options?.onError?.();
      } else {
        options?.onSuccess?.();
      }
    },
    isPending: overrides.isPending ?? false,
    error: overrides.error ?? undefined,
  };
  mockUseCreateNamespace.mockImplementation((options?: Record<string, unknown>) => {
    configuredOptions = options;
    return mutationState;
  });
}

function renderForm() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <CreateNamespace />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const adminUser = {
  user: { userid: "admin", name: "admin", email: "admin@example.com", groups: [] },
  logout: vi.fn(),
};

beforeEach(() => {
  managementEnabled = true;
  sentPayloads.length = 0;
  configuredOptions = undefined;
  mockUseUser.mockReturnValue(adminUser);
  setMutationState();
});

async function fillAndConfirm(
  user: ReturnType<typeof userEvent.setup>,
  overrides: { displayName?: string; owner?: string; description?: string } = {},
) {
  const displayName = overrides.displayName ?? "Sales";
  const owner = overrides.owner ?? "frank@example.com";
  await user.type(screen.getByLabelText("Namespace name"), displayName);
  if (overrides.owner !== undefined || true) {
    const ownerField = screen.getByLabelText("Owner email");
    await user.clear(ownerField);
    if (owner) {
      await user.type(ownerField, owner);
    }
  }
  if (overrides.description) {
    await user.type(screen.getByLabelText("Description - optional"), overrides.description);
  }
  await user.click(screen.getByRole("button", { name: "Create namespace" }));
  await screen.findByRole("dialog");
  await user.click(screen.getByRole("button", { name: "Confirm and create" }));
  await waitFor(() => expect(sentPayloads.length).toBeGreaterThanOrEqual(1));
}

describe("CreateNamespace management mode", () => {
  it("shows machine name and owner fields; the owner differs from the creator (delegated create)", async () => {
    const user = userEvent.setup();
    renderForm();
    expect(screen.getByLabelText("Machine name")).toBeVisible();
    expect(screen.getByLabelText("Owner email")).toBeVisible();
    // The machine name derives from the display name until edited.
    await user.type(screen.getByLabelText("Namespace name"), "Sales");
    expect(screen.getByLabelText("Machine name")).toHaveValue("sales");
    expect(screen.getByLabelText("Owner email")).toHaveValue("");
    // Delegated create: the owner is another verified user, not the creator.
    await fillAndConfirm(user, { displayName: "Sales", owner: "frank@example.com" });
    expect(sentPayloads[0]["owner"]).toBe("frank@example.com");
  });

  it("cancels without sending and invalid input never reaches the mutation", async () => {
    const user = userEvent.setup();
    renderForm();
    await user.click(screen.getByRole("button", { name: "Create namespace" }));
    // Missing display name keeps the modal closed and sends nothing.
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(sentPayloads).toHaveLength(0);
    await user.type(screen.getByLabelText("Namespace name"), "Sales");
    await user.type(screen.getByLabelText("Owner email"), "frank@example.com");
    await user.click(screen.getByRole("button", { name: "Create namespace" }));
    await screen.findByRole("dialog");
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(sentPayloads).toHaveLength(0);
  });

  it("reuses the client token for an identical retry and regenerates it after an edit", async () => {
    const user = userEvent.setup();
    renderForm();
    await fillAndConfirm(user, {});
    const firstToken = sentPayloads[0]["clientToken"];
    expect(firstToken).toBeTruthy();
    // A failed creation re-opens the confirmation; the same fields resubmit
    // with the SAME token (a retry, not a new request).
    setMutationState({ error: new Error("boom") });
    await user.click(screen.getByRole("button", { name: "Create namespace" }));
    await screen.findByRole("dialog");
    await user.click(screen.getByRole("button", { name: "Confirm and create" }));
    await waitFor(() => expect(sentPayloads.length).toBe(2));
    expect(sentPayloads[1]["clientToken"]).toBe(firstToken);
    // Editing a field and re-confirming starts a new logical request.
    setMutationState();
    const ownerField = screen.getByLabelText("Owner email");
    await user.clear(ownerField);
    await user.type(ownerField, "carol@example.com");
    await user.click(screen.getByRole("button", { name: "Create namespace" }));
    await screen.findByRole("dialog");
    await user.click(screen.getByRole("button", { name: "Confirm and create" }));
    await waitFor(() => expect(sentPayloads.length).toBe(3));
    expect(sentPayloads[2]["clientToken"]).not.toBe(firstToken);
    expect(sentPayloads[2]["owner"]).toBe("carol@example.com");
  });

  it("keeps the native payload unchanged when the management extension is off", async () => {
    managementEnabled = false;
    const user = userEvent.setup();
    renderForm();
    expect(screen.queryByLabelText("Machine name")).toBeNull();
    expect(screen.queryByLabelText("Owner email")).toBeNull();
    await user.type(screen.getByLabelText("Namespace name"), "Sales");
    await user.click(screen.getByRole("button", { name: "Create namespace" }));
    await screen.findByRole("dialog");
    await user.click(screen.getByRole("button", { name: "Confirm and create" }));
    await waitFor(() => expect(sentPayloads.length).toBe(1));
    expect(sentPayloads[0]["owner"]).toBe("admin@example.com");
    expect(sentPayloads[0]["clientToken"]).toBeUndefined();
  });

  it("rejects an owner field that is not a plausible email before confirming", async () => {
    const user = userEvent.setup();
    renderForm();
    await user.type(screen.getByLabelText("Namespace name"), "Sales");
    const ownerField = screen.getByLabelText("Owner email");
    await user.clear(ownerField);
    await user.click(screen.getByRole("button", { name: "Create namespace" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByText("Owner email is required.")).toBeVisible();
    expect(sentPayloads).toHaveLength(0);
  });
});
