// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 task 5.4 component tests: reference registration and local
 * revisions are distinct sources; publishing only the confirmed selection
 * does not move the active version; deploying with a stale sequence or a
 * failed result leaves the previously active version on screen.
 */
import React from "react";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithAppProviders } from "../../../tests/helpers/render";
import { LocalOntologyVersions } from "./LocalOntologyVersions";

const api = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
}));
vi.mock("@components/ApiClientProvider", () => ({ useApiClient: () => api }));

const REV_A = {
  revisionId: "v1",
  ontologyId: "urn:order",
  source: { registrationId: "reg-order", ontologyId: "urn:order" },
};
const REV_B = {
  revisionId: "v2",
  ontologyId: "urn:order",
  source: { registrationId: "reg-order", ontologyId: "urn:order" },
};
const REV_OTHER = {
  revisionId: "v1",
  ontologyId: "urn:other",
  source: { registrationId: "reg-other", ontologyId: "urn:other" },
};

describe("LocalOntologyVersions", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.get.mockImplementation((path: string) => {
      if (String(path).includes("/revisions"))
        return Promise.resolve({ items: [REV_A, REV_B] });
      if (String(path).includes("/releases")) {
        return Promise.resolve({
          items: [],
          activeReleaseId: "rel-A",
          updateSeq: 1,
        });
      }
      return Promise.resolve({});
    });
    api.post.mockImplementation((path: string) => {
      if (String(path).endsWith("/revisions")) {
        return Promise.resolve({
          revisionId: "v3",
          registrationId: "reg-order",
        });
      }
      if (String(path).endsWith("/releases")) {
        return Promise.resolve({
          releaseId: "rel-B",
          manifestSha256: "abc",
          graphs: [],
        });
      }
      if (String(path).endsWith("/deployments")) {
        return Promise.resolve({
          deploymentId: "dep-1",
          releaseId: "rel-B",
          status: "pending",
        });
      }
      return Promise.resolve({});
    });
  });

  it("keeps the active release A visible after publishing B", async () => {
    renderWithAppProviders(
      <LocalOntologyVersions namespaceId="ns-1" accountId="alice" />,
    );
    await waitFor(() => expect(screen.getByText("urn:order:v1")).toBeTruthy());
    expect(screen.getByText(/Active release: rel-A/)).toBeTruthy();

    // Select exactly revision B, publish.
    fireEvent.click(screen.getByText("urn:order:v2"));
    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Publish selected revisions" }),
      );
    });
    await waitFor(() =>
      expect(screen.getByTestId("versions-message").textContent).toContain(
        "rel-B",
      ),
    );

    // Only B was sent; A was not auto-included.
    const publish = api.post.mock.calls.find((c) =>
      String(c[0]).endsWith("/releases"),
    );
    expect(publish?.[1]).toMatchObject({ revisionIds: ["urn:order:v2"] });
    expect(publish?.[1].revisionIds).not.toContain("urn:order:v1");
    // Active stays A until deployment.
    expect(screen.getByText(/Active release: rel-A/)).toBeTruthy();
    expect(screen.getByTestId("versions-message").textContent).toContain(
      "Active version unchanged",
    );
  });

  it("selects one ontology's v1 when another ontology also has v1", async () => {
    api.get.mockImplementation((path: string) => {
      if (String(path).includes("/revisions"))
        return Promise.resolve({ items: [REV_A, REV_OTHER] });
      if (String(path).includes("/releases")) {
        return Promise.resolve({
          items: [],
          activeReleaseId: "rel-A",
          updateSeq: 1,
        });
      }
      return Promise.resolve({});
    });
    renderWithAppProviders(
      <LocalOntologyVersions namespaceId="ns-1" accountId="alice" />,
    );
    await waitFor(() => expect(screen.getByText("urn:other:v1")).toBeTruthy());
    fireEvent.click(screen.getByText("urn:other:v1"));
    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Publish selected revisions" }),
      );
    });
    await waitFor(() =>
      expect(screen.getByTestId("versions-message").textContent).toContain(
        "rel-B",
      ),
    );
    const publish = api.post.mock.calls.find((c) =>
      String(c[0]).endsWith("/releases"),
    );
    expect(publish?.[1]).toMatchObject({ revisionIds: ["urn:other:v1"] });
  });

  it("does not auto-include unselected revisions", async () => {
    renderWithAppProviders(
      <LocalOntologyVersions namespaceId="ns-1" accountId="alice" />,
    );
    await waitFor(() => expect(screen.getByText("urn:order:v1")).toBeTruthy());
    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Publish selected revisions" }),
      );
    });
    await waitFor(() =>
      expect(screen.getByTestId("versions-message").textContent).toContain(
        "Select at least one",
      ),
    );
    expect(
      api.post.mock.calls.some((c) => String(c[0]).endsWith("/releases")),
    ).toBe(false);
  });

  it("creates a revision from the registration source, not the reference content", async () => {
    renderWithAppProviders(
      <LocalOntologyVersions namespaceId="ns-1" accountId="alice" />,
    );
    await waitFor(() => expect(screen.getByText("urn:order:v1")).toBeTruthy());
    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Import new revision" }),
      );
    });
    await waitFor(() =>
      expect(screen.getByTestId("versions-message").textContent).toContain(
        "Created revision v3.",
      ),
    );
    const create = api.post.mock.calls.find((c) =>
      String(c[0]).endsWith("/revisions"),
    );
    expect(create?.[1]).toMatchObject({
      registrationId: "reg-order",
      clientToken: expect.any(String),
    });
    // No induction publish call is made.
    expect(
      api.post.mock.calls.some((c) => String(c[0]).includes("induce")),
    ).toBe(false);
  });

  it("keeps the previous active release on a failed deployment", async () => {
    api.get.mockImplementation((path: string) => {
      if (String(path).includes("/revisions"))
        return Promise.resolve({ items: [REV_A, REV_B] });
      if (String(path).includes("/deployments/dep-1")) {
        return Promise.resolve({
          deploymentId: "dep-1",
          releaseId: "rel-B",
          status: "failed",
          error: "stale-seq: deployment conflict",
        });
      }
      if (String(path).includes("/releases")) {
        return Promise.resolve({
          items: [],
          activeReleaseId: "rel-A",
          updateSeq: 1,
        });
      }
      return Promise.resolve({});
    });
    renderWithAppProviders(
      <LocalOntologyVersions namespaceId="ns-1" accountId="alice" />,
    );
    await waitFor(() => expect(screen.getByText("urn:order:v1")).toBeTruthy());
    // Publish B first so the Deploy button is enabled.
    fireEvent.click(screen.getByText("urn:order:v2"));
    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Publish selected revisions" }),
      );
    });
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Deploy" }).hasAttribute("disabled"),
      ).toBe(false),
    );
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Deploy" }));
    });
    await waitFor(() =>
      expect(screen.getByTestId("versions-message").textContent).toContain(
        "stale-seq",
      ),
    );
    expect(screen.getByText(/Active release: rel-A/)).toBeTruthy();
  });
});
