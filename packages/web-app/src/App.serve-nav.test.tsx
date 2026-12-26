// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The Serve group holds the Playground and the MCP Server page. Whether the
// console runs the self-hosted profile or the default cloud branch, both
// entries sit in the same order and open the same shell chrome: the sidebar
// highlights the entry, the breadcrumb reads COA › Serve › Page, and the
// content header repeats the page name. The /mcp address also opens directly
// (bookmark or refresh) and resolves to the same chrome.

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { describe, expect, it, onTestFinished, vi } from "vitest";
import { RuntimeConfigContext } from "@components/RuntimeContext";
import App from "./App";

vi.mock("./auth", () => ({
  useUser: () => ({
    user: { profile: { email: "demo@example.test" } },
    logout: vi.fn(),
  }),
}));

// Signed in with no namespace selected: the Serve pages are
// namespace-independent, so their entries must work with the switcher empty.
vi.mock("./components/NamespaceProvider", () => ({
  NamespaceProvider: ({ children }: { children: React.ReactNode }) => children,
  useCurrentNamespace: () => ({
    current: undefined,
    namespaceId: "",
    namespaces: [],
    setNamespace: vi.fn(),
    isLoading: false,
  }),
}));

vi.mock("./pages/PlaygroundHelpPanel", () => ({
  PlaygroundHelpPanel: () => <p>PLAYGROUND HELP</p>,
}));

// The landing and Playground pages are not what these tests look at.
vi.mock("./pages/ProfilePage", () => ({
  ProfilePage: () => <p>PROFILE PAGE</p>,
}));
vi.mock("./pages/HomePage", () => ({
  HomePage: () => <p>HOME PAGE</p>,
}));
vi.mock("./pages/Playground", () => ({
  Playground: () => <p>PLAYGROUND PAGE</p>,
}));

const OIDC = {
  authority: "https://idp.example.test",
  clientId: "client",
};

// Self-hosted profile (VS-CONSOLE-01) without mcpRuntimeArn: the MCP Server
// page degrades to its not-configured warning.
const SELF_HOSTED = {
  region: "us-east-1",
  authority: OIDC.authority,
  clientId: OIDC.clientId,
  localProfile: true,
  oidcConfig: OIDC,
};

// The default cloud branch: the same Serve entries, no local extensions.
const DEFAULT_CLOUD = {
  region: "us-east-1",
  authority: OIDC.authority,
  clientId: OIDC.clientId,
  oidcConfig: OIDC,
};

function renderAt(
  path: string,
  runtime: Record<string, unknown> = SELF_HOSTED,
) {
  // happy-dom lays out nothing: a wide layout keeps the side nav visible.
  const box = vi
    .spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockReturnValue(new DOMRect(0, 0, 1280, 40));
  onTestFinished(() => box.mockRestore());
  const { container } = render(
    <RuntimeConfigContext.Provider
      value={runtime as React.ContextType<typeof RuntimeConfigContext>}
    >
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter initialEntries={[path]}>
          <App />
        </MemoryRouter>
      </QueryClientProvider>
    </RuntimeConfigContext.Provider>,
  );
  const layout = createWrapper(container).findAppLayoutToolbar()!;
  const sideNav = createWrapper(
    layout.findNavigation()!.getElement(),
  ).findSideNavigation()!;
  return { layout, sideNav };
}

/**
 * The breadcrumb trail in order. happy-dom measures no layout, so the visible
 * trail collapses to a dropdown; BreadcrumbGroup's rendered list mirrors the
 * items prop either way, so assert on its item order.
 */
function expectCrumbTrail(crumbs: HTMLElement, ...trail: string[]) {
  const items = [...crumbs.querySelectorAll("ol > li")].map(
    (li) => li.textContent,
  );
  expect(items).toEqual(trail);
}

/** The shell chrome the MCP Server page must show wherever it opened from. */
function expectMcpChrome({ layout, sideNav }: ReturnType<typeof renderAt>) {
  expect(sideNav.findActiveLink()!.getElement().textContent).toBe(
    "MCP Server",
  );
  expectCrumbTrail(layout.findBreadcrumbs()!.getElement(), "COA", "Serve", "MCP Server");
  expect(
    screen.getByRole("heading", { name: "MCP Server", level: 1 }),
  ).toBeInTheDocument();
}

describe("the Serve entries in the self-hosted console", () => {
  it("orders Playground before MCP Server", () => {
    const { sideNav } = renderAt("/");
    const playground = sideNav.findLinkByHref("/playground")!.getElement();
    const mcp = sideNav.findLinkByHref("/mcp")!.getElement();
    expect(
      playground.compareDocumentPosition(mcp) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("opens MCP Server from the sidebar, with the not-configured warning", async () => {
    const chrome = renderAt("/");
    fireEvent.click(chrome.sideNav.findLinkByHref("/mcp")!.getElement());
    await screen.findByRole("heading", { name: "MCP Server", level: 1 });
    expectMcpChrome(chrome);
    expect(
      screen.getByText(
        "MCP endpoint not configured. Deploy the MCP stack and ensure mcpRuntimeArn is present in runtime-config.json.",
      ),
    ).toBeInTheDocument();
  });

  it("opens /mcp directly with the same chrome", () => {
    const chrome = renderAt("/mcp");
    expectMcpChrome(chrome);
  });
});

describe("the Serve entries in the default console", () => {
  it("opens MCP Server from the sidebar with the same chrome", async () => {
    const chrome = renderAt("/", DEFAULT_CLOUD);
    fireEvent.click(chrome.sideNav.findLinkByHref("/mcp")!.getElement());
    await screen.findByRole("heading", { name: "MCP Server", level: 1 });
    expectMcpChrome(chrome);
  });

  it("opens /mcp directly with the same chrome", () => {
    const chrome = renderAt("/mcp", DEFAULT_CLOUD);
    expectMcpChrome(chrome);
  });

  it("opens Playground from the sidebar", async () => {
    const chrome = renderAt("/", DEFAULT_CLOUD);
    fireEvent.click(
      chrome.sideNav.findLinkByHref("/playground")!.getElement(),
    );
    expect(await screen.findByText("PLAYGROUND PAGE")).toBeInTheDocument();
    expect(chrome.sideNav.findActiveLink()!.getElement().textContent).toBe(
      "Playground",
    );
    expectCrumbTrail(
      chrome.layout.findBreadcrumbs()!.getElement(),
      "COA",
      "Serve",
      "Playground",
    );
  });
});
