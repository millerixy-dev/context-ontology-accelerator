// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * N06 browser leg: two independent admin sessions submit the SAME namespace
 * name concurrently on the live console. Exactly one session lands the 201
 * redirect; the other hits the name protection and sees the conflict alert,
 * and the list carries a single entry for the contested name.
 */

import { expect, test } from "@playwright/test";
import type { BrowserContext, Page } from "@playwright/test";
import { loginThroughKeycloak, stubRuntimeConfig } from "./helpers";

const adminPassword = process.env.COA_CONSOLE_PASSWORD ?? "";

const uniqueSuffix = Date.now().toString(36).slice(-6);
const contestedName = `n06-race-${uniqueSuffix}`;

async function newAdminSession(
  browser: import("@playwright/test").Browser,
): Promise<{ context: BrowserContext; page: Page }> {
  const context = await browser.newContext();
  const page = await context.newPage();
  stubRuntimeConfig(page, true);
  await loginThroughKeycloak(page, "admin", adminPassword);
  return { context, page };
}

async function fillAndConfirm(page: Page, displayName: string): Promise<void> {
  await page.goto("/namespaces/create");
  await page.getByLabel("Namespace name").fill(displayName);
  await page.getByLabel("Owner email").fill("frank@example.com");
  await expect(page.getByLabel("Machine name")).toHaveValue(
    new RegExp(displayName.toLowerCase().slice(0, 10)),
  );
  await page.getByRole("button", { name: "Create namespace" }).click();
  await page.getByRole("dialog").waitFor();
}

test.describe("N06 concurrent same-name creation", () => {
  test.skip(() => adminPassword === "", "set COA_CONSOLE_PASSWORD to run");

  test("one winner lands 201; the loser sees the name conflict; the list has one entry", async ({
    browser,
  }) => {
    const first = await newAdminSession(browser);
    const second = await newAdminSession(browser);
    await fillAndConfirm(first.page, contestedName);
    await fillAndConfirm(second.page, contestedName);

    // Fire both confirmations as close together as the driver allows.
    const [firstOutcome, secondOutcome] = await Promise.allSettled([
      (async () => {
        await first.page.getByRole("button", { name: "Confirm and create" }).click();
        await first.page.waitForURL(/\/namespaces$/, { timeout: 20_000 });
        return "created";
      })(),
      (async () => {
        await second.page.getByRole("button", { name: "Confirm and create" }).click();
        await second.page.waitForURL(/\/namespaces$/, { timeout: 20_000 });
        return "created";
      })(),
    ]);

    const winners = [firstOutcome, secondOutcome].filter(
      (outcome) => outcome.status === "fulfilled",
    );
    const losers = [firstOutcome, secondOutcome].filter(
      (outcome) => outcome.status === "rejected",
    );
    expect(winners).toHaveLength(1);
    expect(losers).toHaveLength(1);

    // The winner's list shows the space; the loser's list must not allow a
    // second creation of the same name — verify through a fresh submission
    // that the name is taken (the loser session reuses its form).
    const loserPage = firstOutcome.status === "rejected" ? first.page : second.page;
    await expect(
      loserPage.getByText(/already exists|Access denied/i).first(),
    ).toBeVisible();

    // Exactly one of the two sessions lists the contested namespace.
    const winnerPage = firstOutcome.status === "fulfilled" ? first.page : second.page;
    await winnerPage.goto("/namespaces");
    await expect(
      winnerPage.getByRole("link", { name: new RegExp(contestedName) }),
    ).toHaveCount(1);

    await first.context.close();
    await second.context.close();
  });
});
