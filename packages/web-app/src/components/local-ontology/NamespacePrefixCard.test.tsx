// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The namespace settings' induce-prefix card
 * (vs-console-induce-prefix-reuse): readonly once confirmed, a confirm form
 * with a normalization preview and an induced-ontology verification block
 * before that, server message pass-through on failures, and nothing rendered
 * when the runtime flag is off.
 */

import React from "react";
import {
  render,
  screen,
  fireEvent,
  waitFor,
  cleanup,
  within,
} from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { NamespacePrefixCard } from "./NamespacePrefixCard";
import {
  RuntimeConfigContext,
  localOntologyPrefixEnabled,
} from "../RuntimeContext";

const getNamespacePrefixBinding = vi.fn();
const confirmNamespacePrefix = vi.fn();
const listOntologies = vi.fn();
vi.mock("../../services/ontology-engine", () => ({
  getNamespacePrefixBinding: (...args: unknown[]) =>
    getNamespacePrefixBinding(...args),
  confirmNamespacePrefix: (...args: unknown[]) =>
    confirmNamespacePrefix(...args),
  listOntologies: (...args: unknown[]) => listOntologies(...args),
}));

vi.mock("@components/ApiClientProvider", () => {
  // Identity MUST be stable across renders: fetchBinding lists apiClient in
  // its useCallback deps, so a fresh client literal per call would re-run the
  // read effect on every render and never let the card settle.
  const stableClient = { get: vi.fn(), post: vi.fn(), put: vi.fn() };
  return { useApiClient: () => stableClient };
});

const CONFIRMED = "http://coa.local/pc#";

const runtimeOn = {
  region: "us-east-1",
  authority: "https://mock-authority",
  clientId: "mock-client-id",
  localProfile: true,
  localOntologyPrefix: true,
} as unknown as React.ComponentProps<
  typeof RuntimeConfigContext.Provider
>["value"];
const runtimeOff = {
  region: "us-east-1",
  authority: "https://mock-authority",
  clientId: "mock-client-id",
  localProfile: true,
} as unknown as React.ComponentProps<
  typeof RuntimeConfigContext.Provider
>["value"];

function card(on: boolean) {
  return (
    <RuntimeConfigContext.Provider value={on ? runtimeOn : runtimeOff}>
      <NamespacePrefixCard namespaceId="ns-1" />
    </RuntimeConfigContext.Provider>
  );
}

function confirmedView() {
  return {
    status: "confirmed",
    ontologyUriPrefix: CONFIRMED,
    confirmedBy: "admin@example.com",
    confirmedAt: "2026-12-25T00:00:00Z",
  };
}

beforeEach(() => {
  cleanup();
  vi.clearAllMocks();
  getNamespacePrefixBinding.mockResolvedValue({ status: "unconfigured" });
  listOntologies.mockResolvedValue([]);
});

afterEach(() => {
  cleanup();
});

describe("NamespacePrefixCard", () => {
  it("renders nothing when the prefix flag is off", () => {
    const { container } = render(card(false));
    expect(container).toBeEmptyDOMElement();
    expect(getNamespacePrefixBinding).not.toHaveBeenCalled();
  });

  it("shows the confirmed binding readonly with its confirmation metadata", async () => {
    getNamespacePrefixBinding.mockResolvedValue(confirmedView());
    render(card(true));

    await waitFor(() =>
      expect(screen.getByDisplayValue(CONFIRMED)).toBeInTheDocument(),
    );
    expect(screen.getByDisplayValue(CONFIRMED)).toHaveAttribute("readonly");
    expect(screen.getByText("admin@example.com")).toBeInTheDocument();
    expect(screen.getByText("Confirmed")).toBeInTheDocument();
    // No confirm form once confirmed: the value is fixed.
    expect(screen.queryByText("Confirm prefix")).toBeNull();
  });

  it("offers the confirm form with a normalization preview while unconfirmed", async () => {
    render(card(true));
    await waitFor(() =>
      expect(
        screen.getByPlaceholderText("http://coa.local/pc#"),
      ).toBeInTheDocument(),
    );

    const input = screen.getByPlaceholderText("http://coa.local/pc#");
    // Empty draft → confirm disabled.
    expect(
      screen.getByRole("button", { name: "Confirm prefix" }),
    ).toBeDisabled();
    fireEvent.change(input, { target: { value: "http://coa.local/pc" } });
    expect(
      screen.getByText("Will be saved as http://coa.local/pc#"),
    ).toBeInTheDocument();

    // An explicit trailing # (or /) is kept verbatim.
    fireEvent.change(input, { target: { value: "http://coa.local/pc/" } });
    expect(
      screen.getByText("Will be saved as http://coa.local/pc/"),
    ).toBeInTheDocument();
  });

  it("confirms the typed value and switches to the readonly view on success", async () => {
    confirmNamespacePrefix.mockResolvedValue(confirmedView());
    render(card(true));
    const input = await screen.findByPlaceholderText("http://coa.local/pc#");
    fireEvent.change(input, { target: { value: " http://coa.local/pc " } });

    const confirm = screen.getByRole("button", { name: "Confirm prefix" });
    expect(confirm).toBeEnabled();
    fireEvent.click(confirm);

    await waitFor(() =>
      expect(confirmNamespacePrefix).toHaveBeenCalledWith(
        expect.anything(),
        "ns-1",
        "http://coa.local/pc",
      ),
    );
    await waitFor(() =>
      expect(screen.getByDisplayValue(CONFIRMED)).toBeInTheDocument(),
    );
  });

  it("verifies the value against the namespace's single induced registration, failed imports included", async () => {
    listOntologies.mockResolvedValue([
      {
        ontologyId: "http://coa.local/pc#",
        title: "Procurement",
        ontologyType: "induced",
        parseStatus: "parse_error",
        embeddingCount: 0,
      },
    ]);
    render(card(true));

    await screen.findByText("Existing induced ontology to verify against");
    expect(screen.getByText("http://coa.local/pc#")).toBeInTheDocument();
    // The import-failed ingest state is shown, not hidden.
    expect(screen.getByText("Parse failed")).toBeInTheDocument();
    expect(listOntologies).toHaveBeenCalledWith(expect.anything(), "ns-1", {
      ontology_type: "induced",
    });
  });

  it("warns instead of verifying when the namespace holds multiple induced ontologies", async () => {
    listOntologies.mockResolvedValue([
      { ontologyId: "http://a#", ontologyType: "induced" },
      { ontologyId: "http://b#", ontologyType: "induced" },
    ]);
    render(card(true));

    await screen.findByText(
      "This namespace has 2 induced ontologies; resolve them to one before confirming a prefix.",
    );
    expect(
      screen.queryByText("Existing induced ontology to verify against"),
    ).toBeNull();
  });

  it("surfaces a confirm denial without disclosing any saved value", async () => {
    confirmNamespacePrefix.mockRejectedValue(
      new Error("Access denied for this namespace."),
    );
    render(card(true));
    const input = await screen.findByPlaceholderText("http://coa.local/pc#");
    fireEvent.change(input, { target: { value: "http://coa.local/pc#" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm prefix" }));

    const alert = await screen.findByText("The prefix was not confirmed");
    expect(
      within(alert.closest('[class*="alert"]') ?? alert).getByText(
        "Access denied for this namespace.",
      ),
    ).toBeInTheDocument();
    // The form stays; no confirmed view, no readonly prefix shown. The draft
    // input still holds the typed value, so query the readonly field instead.
    expect(screen.queryByTestId("confirmed-prefix-value")).toBeNull();
    expect(
      screen.getByPlaceholderText("http://coa.local/pc#"),
    ).toBeInTheDocument();
  });

  it("surfaces a confirm conflict message from the server", async () => {
    confirmNamespacePrefix.mockRejectedValue(
      new Error(
        "Namespace 'ns-1' already confirmed the prefix 'http://other#'; confirmed values are fixed for the namespace's lifetime.",
      ),
    );
    render(card(true));
    const input = await screen.findByPlaceholderText("http://coa.local/pc#");
    fireEvent.change(input, { target: { value: "http://coa.local/pc#" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm prefix" }));

    await screen.findByText(/already confirmed the prefix/);
  });

  it("surfaces a read failure with retry and refetches", async () => {
    getNamespacePrefixBinding.mockRejectedValueOnce(new Error("store down"));
    render(card(true));

    await screen.findByText("store down");
    expect(
      screen.getByText("Failed to load the confirmed prefix"),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(getNamespacePrefixBinding).toHaveBeenCalledTimes(2),
    );
    await waitFor(() =>
      expect(
        screen.getByPlaceholderText("http://coa.local/pc#"),
      ).toBeInTheDocument(),
    );
  });

  it("registers the flag helper against the runtime config", () => {
    expect(localOntologyPrefixEnabled(runtimeOn)).toBe(true);
    expect(localOntologyPrefixEnabled(runtimeOff)).toBe(false);
    expect(localOntologyPrefixEnabled(undefined)).toBe(false);
  });
});
