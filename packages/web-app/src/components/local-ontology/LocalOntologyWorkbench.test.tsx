// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 task 5.1: the Namespace detail entry is flag-gated. With the
 * local ontology flag off (or on the AWS branch) no local workbench is shown;
 * the workbench only reaches the local API — never induction or cloud paths.
 */
import React from "react";
import { screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithAppProviders } from "../../../tests/helpers/render";
import { LocalOntologyWorkbench } from "./LocalOntologyWorkbench";

const api = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
}));
vi.mock("@components/ApiClientProvider", () => ({ useApiClient: () => api }));

// Stub the three children so this test isolates entry composition/wiring.
vi.mock("./LocalOntologyImport", () => ({
  LocalOntologyImport: () => <div data-testid="child-import" />,
}));
vi.mock("./LocalOntologyCatalog", () => ({
  LocalOntologyCatalog: () => <div data-testid="child-catalog" />,
}));
vi.mock("./LocalOntologyVersions", () => ({
  LocalOntologyVersions: () => <div data-testid="child-versions" />,
}));

describe("LocalOntologyWorkbench", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.get.mockResolvedValue({ ontologies: [] });
  });

  it("composes catalog, import and versions behind one tab set", async () => {
    renderWithAppProviders(
      <LocalOntologyWorkbench namespaceId="ns-1" accountId="alice" />,
    );
    await waitFor(() => expect(screen.getByText("Catalog")).toBeTruthy());
    expect(screen.getByText("Upload ontology")).toBeTruthy();
    expect(screen.getByText("Versions")).toBeTruthy();
    expect(screen.getByTestId("child-catalog")).toBeTruthy();
  });

  it("never calls an induction or cloud ontology path", async () => {
    renderWithAppProviders(
      <LocalOntologyWorkbench namespaceId="ns-1" accountId="alice" />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("child-catalog")).toBeTruthy(),
    );
    const allPaths = [...api.get.mock.calls, ...api.post.mock.calls].map((c) =>
      String(c[0]),
    );
    expect(allPaths.some((p) => /induce|proposal|cloud/.test(p))).toBe(false);
  });
});
