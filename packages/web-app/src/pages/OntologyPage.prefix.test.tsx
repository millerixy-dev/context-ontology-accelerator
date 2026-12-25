// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Induce dialog under the induce-prefix reuse extension
 * (vs-console-induce-prefix-reuse). Flag-off keeps the native hardcoded
 * prefix byte-identical; flag-on auto-reads the namespace's confirmed prefix
 * on open, displays it readonly, gates Start on a confirmed read, submits
 * that value on both trigger paths, and names the binding guard's own 409
 * codes. A late read after a namespace switch or a dialog close is dropped.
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
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { OntologyPage } from "./OntologyPage";
import { RuntimeConfigContext } from "../components/RuntimeContext";
// The mocked module's ApiError: the page's 409 branch reads
// `e instanceof ApiError && e.status === 409`, so the guard test must
// construct exactly this class.
import { ApiError } from "@components/ApiClientProvider";

const listOntologies = vi.fn();
const listFoundationalOntologies = vi.fn();
const listAllProposals = vi.fn();
const triggerInduction = vi.fn();
const getInductionJob = vi.fn();
const getInducePrefixBinding = vi.fn();
vi.mock("../services/ontology-engine", () => ({
  listOntologies: (...args: unknown[]) => listOntologies(...args),
  listFoundationalOntologies: (...args: unknown[]) =>
    listFoundationalOntologies(...args),
  listAllProposals: (...args: unknown[]) => listAllProposals(...args),
  triggerInduction: (...args: unknown[]) => triggerInduction(...args),
  getInductionJob: (...args: unknown[]) => getInductionJob(...args),
  getInducePrefixBinding: (...args: unknown[]) =>
    getInducePrefixBinding(...args),
  uploadOntologyFile: vi.fn(),
  loadFoundationalOntology: vi.fn(),
  deleteOntology: vi.fn(),
  listOntologyVersions: vi.fn(),
  getOntologyVersion: vi.fn(),
  deployOntologyVersion: vi.fn(),
}));

// Same stable-client + ApiError shape as OntologyPage.test.tsx: identity
// stays stable across renders and the 409 branch reads a numeric `status`
// and a string `code`.
const mockApiGet = vi.fn();
vi.mock("@components/ApiClientProvider", () => {
  class ApiError extends Error {
    constructor(
      public readonly status: number,
      public readonly code: string,
      message: string,
    ) {
      super(message);
    }
  }
  const stableClient = {
    get: (...args: unknown[]) => mockApiGet(...args),
  };
  return {
    useApiClient: () => stableClient,
    ApiError,
  };
});

vi.mock("./ontology/induce/InductionStages", () => ({
  InductionStages: () => null,
}));

vi.mock("@api-hooks/use-can-manage-ontology", () => ({
  useCanManageOntology: () => true,
}));

const CONFIRMED = "http://coa.local/pc#";
const HARDCODED = "http://coa.amazon.com/namespace/ns/ontology/induced#";

const runtimeWithPrefix = {
  region: "us-east-1",
  authority: "https://mock-authority",
  clientId: "mock-client-id",
  localProfile: true,
  localOntologyPrefix: true,
} as unknown as React.ComponentProps<
  typeof RuntimeConfigContext.Provider
>["value"];

function page() {
  return (
    <MemoryRouter initialEntries={["/namespaces/ns/ontology"]}>
      <Routes>
        <Route
          path="/namespaces/:namespaceId/ontology"
          element={<OntologyPage />}
        />
      </Routes>
    </MemoryRouter>
  );
}

/** The page under the flag-on runtime; `on` wraps in the provider. */
function renderPage(on: boolean) {
  const tree = on ? (
    <RuntimeConfigContext.Provider value={runtimeWithPrefix}>
      {page()}
    </RuntimeConfigContext.Provider>
  ) : (
    page()
  );
  return render(tree);
}

function confirmedBinding() {
  return {
    status: "confirmed",
    ontologyUriPrefix: CONFIRMED,
    confirmedBy: "admin",
    confirmedAt: "2026-12-25T00:00:00Z",
  };
}

function isButtonDisabled(button: HTMLElement | null | undefined): boolean {
  return (
    !!button &&
    (button.hasAttribute("disabled") ||
      button.getAttribute("aria-disabled") === "true")
  );
}

function startButton(): HTMLElement {
  // The header button and (when open) the modal footer button share the
  // label; the modal's is the last one in the DOM.
  return screen
    .getAllByText("Start induction")
    .map((el) => el.closest("button"))
    .at(-1)!;
}

async function openModal() {
  fireEvent.click(await screen.findByText("Start induction"));
  await screen.findByText("Strategy");
}

/** The default strategy is table_to_ontology, which keeps Start disabled
 *  until a source is selected — switch to the bridge, which needs none. */
async function selectBridgeStrategy() {
  const strategyTrigger = screen
    .getByText("Table to Ontology")
    .closest("button");
  expect(strategyTrigger).not.toBeNull();
  fireEvent.mouseDown(strategyTrigger!);
  const bridgeOption = await screen.findByRole("option", {
    name: /Bridge documents to tables/,
  });
  fireEvent.mouseUp(bridgeOption);
  fireEvent.click(bridgeOption);
  await screen.findByText(
    /The bridge runs on this namespace's accepted ontology/,
  );
}

beforeEach(() => {
  cleanup();
  vi.clearAllMocks();
  listOntologies.mockResolvedValue([]);
  listFoundationalOntologies.mockResolvedValue({ items: [] });
  listAllProposals.mockResolvedValue([]);
  mockApiGet.mockResolvedValue({ items: [] });
  getInducePrefixBinding.mockResolvedValue(confirmedBinding());
});

afterEach(() => {
  cleanup();
});

describe("Induce dialog — prefix extension off (native contract)", () => {
  it("shows no prefix field and still sends the hardcoded prefix", async () => {
    triggerInduction.mockResolvedValue({ job_id: "job-1" });
    renderPage(false);
    await openModal();

    expect(screen.queryByText("Ontology URI prefix")).toBeNull();
    expect(getInducePrefixBinding).not.toHaveBeenCalled();

    await selectBridgeStrategy();
    fireEvent.click(startButton());
    await waitFor(() => expect(triggerInduction).toHaveBeenCalledTimes(1));
    expect(triggerInduction.mock.calls[0][2].ontology_uri_prefix).toBe(
      HARDCODED,
    );
  });
});

describe("Induce dialog — prefix extension on", () => {
  it("auto-reads the binding on open and displays the confirmed prefix readonly", async () => {
    renderPage(true);
    await openModal();

    expect(getInducePrefixBinding).toHaveBeenCalledWith(
      expect.anything(),
      "ns",
    );
    const input = await screen.findByDisplayValue(CONFIRMED);
    expect(input).toHaveAttribute("readonly");
  });

  it("submits the confirmed prefix on the bridge path", async () => {
    triggerInduction.mockResolvedValue({ job_id: "bridge-job" });
    renderPage(true);
    await openModal();
    await selectBridgeStrategy();
    // Start stays gated until the read landed on a confirmation.
    await screen.findByDisplayValue(CONFIRMED);

    fireEvent.click(startButton());
    await waitFor(() => expect(triggerInduction).toHaveBeenCalledTimes(1));
    const body = triggerInduction.mock.calls[0][2];
    expect(body.ontology_uri_prefix).toBe(CONFIRMED);
    expect(body.strategy).toBe("bridge_to_tables");
  });

  it("submits the confirmed prefix on the table path too", async () => {
    triggerInduction.mockResolvedValue({ job_id: "job-1" });
    mockApiGet.mockImplementation((url: unknown) => {
      const path = String(url);
      if (path.includes("sourceType=DATABASE")) {
        return Promise.resolve({
          items: [{ sourceId: "ds-1", name: "Orders DB", status: "APPROVED" }],
        });
      }
      return Promise.resolve({ items: [] });
    });
    renderPage(true);
    await openModal();

    const trigger = screen.getByText("Select data sources").closest("button");
    expect(trigger).not.toBeNull();
    fireEvent.mouseDown(trigger!);
    const option = await screen.findByRole("option", { name: /Orders DB/ });
    fireEvent.mouseUp(option);
    fireEvent.click(option);
    await waitFor(() => expect(isButtonDisabled(startButton())).toBe(false));
    fireEvent.click(startButton());
    await waitFor(() => expect(triggerInduction).toHaveBeenCalledTimes(1));
    const body = triggerInduction.mock.calls[0][2];
    expect(body.ontology_uri_prefix).toBe(CONFIRMED);
    expect(body.datasource_ids).toEqual(["ds-1"]);
  });

  it("keeps Start disabled while the read is in flight, and does not submit", async () => {
    // A one-shot pending promise: a persistent mockReturnValue here would
    // leave every later test's base impl hanging forever.
    getInducePrefixBinding.mockImplementationOnce(() => new Promise(() => {}));
    renderPage(true);
    await openModal();

    await screen.findByText("Reading the confirmed prefix…");
    expect(isButtonDisabled(startButton())).toBe(true);
    expect(startButton()).toHaveAccessibleDescription(
      "Reading the confirmed prefix…",
    );
    fireEvent.click(startButton());
    expect(triggerInduction).not.toHaveBeenCalled();
  });

  it("blocks Start with the namespace-settings hint while unconfigured", async () => {
    getInducePrefixBinding.mockResolvedValue({ status: "unconfigured" });
    renderPage(true);
    await openModal();

    // The hint renders twice: the form-field alert and Start's disabled
    // reason. Assert the alert via findAllByText, the reason via the button.
    await screen.findAllByText(
      "No prefix has been confirmed for this namespace yet. A platform administrator must confirm one in the namespace settings first.",
    );
    expect(isButtonDisabled(startButton())).toBe(true);
    expect(startButton()).toHaveAccessibleDescription(
      "No prefix has been confirmed for this namespace yet. A platform administrator must confirm one in the namespace settings first.",
    );
  });

  it("blocks Start on a read failure and retries the fetch from the alert", async () => {
    getInducePrefixBinding.mockRejectedValueOnce(new Error("store down"));
    renderPage(true);
    await openModal();
    await selectBridgeStrategy();

    await screen.findByText("Failed to load the confirmed prefix");
    expect(screen.getByText("store down")).toBeInTheDocument();
    expect(isButtonDisabled(startButton())).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(getInducePrefixBinding).toHaveBeenCalledTimes(2),
    );
    await waitFor(() =>
      expect(screen.getByDisplayValue(CONFIRMED)).toBeInTheDocument(),
    );
    expect(isButtonDisabled(startButton())).toBe(false);
  });

  it("surfaces the binding guard's 409 codes instead of the generic review lock", async () => {
    triggerInduction.mockRejectedValue(
      new ApiError(409, "prefix_mismatch", "conflict"),
    );
    renderPage(true);
    await openModal();
    await selectBridgeStrategy();
    await screen.findByDisplayValue(CONFIRMED);
    fireEvent.click(startButton());

    await screen.findByText(
      "The request did not match this namespace's confirmed prefix. Open the Induce dialog again so it reads the confirmed prefix, then start a new induction.",
    );
    // The generic lock message and its side effects must not apply.
    expect(
      screen.queryByText(
        "An induction is already in progress or a proposal is awaiting review for this namespace. Finish reviewing it before starting a new one.",
      ),
    ).toBeNull();
  });

  it("drops a late read that answers after the dialog closed", async () => {
    let resolveFirst: (v: unknown) => void = () => {};
    getInducePrefixBinding.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveFirst = resolve;
        }),
    );
    renderPage(true);
    await openModal();
    fireEvent.click(screen.getAllByText("Cancel").at(-1)!);
    resolveFirst(confirmedBinding());

    // Reopening issues a fresh read; the stale confirmed value from the first
    // fetch never shows.
    getInducePrefixBinding.mockResolvedValueOnce({ status: "unconfigured" });
    await openModal();
    expect(getInducePrefixBinding).toHaveBeenCalledTimes(2);
    await screen.findAllByText(
      "No prefix has been confirmed for this namespace yet. A platform administrator must confirm one in the namespace settings first.",
    );
    expect(screen.queryByDisplayValue(CONFIRMED)).toBeNull();
  });
});
