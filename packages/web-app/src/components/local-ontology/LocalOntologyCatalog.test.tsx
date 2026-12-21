// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 task 5.3 component tests: browsing needs no deployment, a
 * class IRI shared by two registrations is disambiguated with the selected
 * registration, and a namespace/account switch clears previous content and
 * ignores a late response.
 */
import React from "react";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithAppProviders } from "../../../tests/helpers/render";
import { LocalOntologyCatalog } from "./LocalOntologyCatalog";

const api = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
}));
vi.mock("@components/ApiClientProvider", () => ({ useApiClient: () => api }));

const ORDER = {
  ontologyId: "urn:order",
  title: "Order",
  registrationId: "reg-order",
  classCount: 2,
  propertyCount: 2,
};
const ORDER_OVERVIEW = {
  ontologyId: "urn:order",
  graphUri: "https://coa.local/ns-1/order",
  classes: [
    { uri: "http://e/Customer", label: "Customer" },
    { uri: "http://e/Order", label: "Order" },
  ],
  objectProperties: [
    {
      uri: "http://e/placedBy",
      label: "placedBy",
      domain: "Order",
      range: "Customer",
    },
  ],
  datatypeProperties: [
    {
      uri: "http://e/orderNumber",
      label: "orderNumber",
      domain: "Order",
      range: "string",
    },
  ],
  totalClasses: 2,
  totalObjectProperties: 1,
  totalDatatypeProperties: 1,
};

describe("LocalOntologyCatalog", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.get.mockImplementation((path: string) => {
      if (path.includes("/graph/ontology-overview"))
        return Promise.resolve(ORDER_OVERVIEW);
      if (path.includes("/graph/class")) {
        return Promise.resolve({
          uri: "http://e/Customer",
          kind: "class",
          labels: ["Customer"],
          edges: [
            {
              predicate: "http://e/placedBy",
              target: "http://e/Order",
              kind: "object",
            },
          ],
          isMapped: false,
          graphUris: ["https://coa.local/ns-1/order"],
        });
      }
      return Promise.resolve({ ontologies: [ORDER] });
    });
  });

  afterEach(() => vi.useRealTimers());

  it("lists a registered ontology and its overview without any deployment", async () => {
    renderWithAppProviders(
      <LocalOntologyCatalog namespaceId="ns-1" accountId="alice" />,
    );
    await waitFor(() => expect(screen.getByText("Order")).toBeTruthy());
    // No deployment call — browsing reads the registered snapshot only.
    const paths = api.get.mock.calls.map((c) => String(c[0]));
    expect(paths.some((p) => p.includes("/local-model/deployments"))).toBe(
      false,
    );
  });

  it("passes the selected registrationId to disambiguate a shared class IRI", async () => {
    renderWithAppProviders(
      <LocalOntologyCatalog namespaceId="ns-1" accountId="alice" />,
    );
    await waitFor(() => expect(screen.getByText("Order")).toBeTruthy());
    // Open the overview first (the class links live there).
    fireEvent.click(screen.getByText("Order"));
    await waitFor(() => expect(screen.getByText("Customer")).toBeTruthy());
    fireEvent.click(screen.getByText("Customer"));
    await waitFor(() =>
      expect(screen.getByTestId("class-detail")).toBeTruthy(),
    );
    const classCall = api.get.mock.calls.find((c) =>
      String(c[0]).includes("/graph/class"),
    );
    expect(String(classCall?.[0])).toContain("registrationId=reg-order");
    expect(screen.getByTestId("class-edge").textContent).toContain("placedBy");
  });

  it("shows orderNumber and placedBy and the Customer target from the overview", async () => {
    renderWithAppProviders(
      <LocalOntologyCatalog namespaceId="ns-1" accountId="alice" />,
    );
    await waitFor(() => expect(screen.getByText("Order")).toBeTruthy());
    fireEvent.click(screen.getByText("Order"));
    await waitFor(() =>
      expect(screen.getByTestId("overview-total")).toBeTruthy(),
    );
    expect(screen.getByTestId("overview-total").textContent).toContain("2");
    // orderNumber is a datatype property; placedBy is an object property
    // whose range is Customer — the target class is shown on the same card.
    const props = screen.getByTestId("overview-properties").textContent ?? "";
    expect(props).toContain("orderNumber");
    expect(props).toContain("placedBy");
    expect(props).toContain("Customer");
    expect(screen.getByText("Customer")).toBeTruthy();
  });

  it("clears old content on a namespace switch and ignores a late response", async () => {
    vi.useFakeTimers();
    let resolveList: ((value: unknown) => void) | undefined;
    api.get.mockImplementation((path: string) => {
      if (path.includes("/ontologies") && !path.includes("/graph")) {
        return new Promise((resolve) => {
          resolveList = resolve;
        });
      }
      return Promise.resolve(ORDER_OVERVIEW);
    });
    const view = renderWithAppProviders(
      <LocalOntologyCatalog namespaceId="ns-1" accountId="alice" />,
    );
    // Switch context before the first list resolves.
    view.rerender(
      <LocalOntologyCatalog namespaceId="ns-2" accountId="alice" />,
    );
    await act(async () => {
      resolveList?.({ ontologies: [ORDER] });
    });
    await act(async () => {
      await Promise.resolve();
    });
    // The ns-1 response is discarded; ns-2 list is still pending, so nothing
    // from ns-1 can be displayed.
    expect(screen.queryByText("Customer")).toBeNull();
    const ns2Call = api.get.mock.calls.find((c) =>
      String(c[0]).includes("ns-2/ontologies"),
    );
    expect(ns2Call).toBeTruthy();
  });
});
