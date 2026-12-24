// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * N03/N04 — native UI namespace creation (task 3.3).
 *
 * Two namespaces are created through the unmodified native console's
 * CreateNamespace form (English and Japanese), then read back through the
 * native list, detail, and Profile pages against the loopback entry. A JSON
 * manifest of the created namespaces feeds the ExtendDB storage-evidence
 * script; refusals cover duplicate names, invalid machine names, and a
 * non-platform-admin creation attempt.
 */
import { expect, test, type Page } from "@playwright/test";
import { mkdirSync, writeFileSync } from "node:fs";
import {
  adminEmail,
  adminUser,
  apiOrigin,
  installApiAudit,
  installExternalAudit,
  liveEnabled,
  loginThroughKeycloak,
  outsiderUser,
  pageIdToken,
  signOut,
  type ApiExchange,
} from "./helpers";

test.skip(
  !liveEnabled,
  "COA_NNI_TEST_PASSWORD is required for live browser acceptance",
);

const evidenceDir =
  process.env.COA_NNI_EVIDENCE_DIR ??
  `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/browser`;
const manifestPath = `${process.env.HOME}/.coa-vs-native-namespace-identity/evidence/ui-namespaces.json`;

async function shot(page: Page, name: string): Promise<void> {
  await page.screenshot({ path: `${evidenceDir}/${name}.png`, fullPage: true });
}

/** Fill the native create form, confirm the language, and wait for the POST. */
async function createNamespaceViaUi(
  page: Page,
  api: { exchanges: ApiExchange[] },
  options: { displayName: string; languageLabel: RegExp },
): Promise<void> {
  const postsBefore = api.exchanges.filter(
    (e) => e.path === "/namespaces" && e.method === "POST",
  ).length;

  await page.goto("/namespaces");
  await page.getByRole("button", { name: /create namespace/i }).click();
  await expect(
    page.getByRole("heading", { name: /create namespace/i }),
  ).toBeVisible();
  await page.getByLabel(/namespace name/i).fill(options.displayName);
  await page.getByRole("radio", { name: options.languageLabel }).check();
  await shot(page, "n03-form");

  await page.getByRole("button", { name: /create namespace/i }).click();
  const confirm = page.getByLabel(/confirm namespace language/i);
  await expect(confirm).toBeVisible();
  await expect(confirm.getByText(/nni-ui-/)).toBeVisible();
  await confirm.getByRole("button", { name: /confirm and create/i }).click();

  await expect
    .poll(
      () =>
        api.exchanges.filter(
          (e) => e.path === "/namespaces" && e.method === "POST",
        ).length,
      { timeout: 15_000 },
    )
    .toBeGreaterThan(postsBefore);
  const post = api.exchanges
    .filter((e) => e.path === "/namespaces" && e.method === "POST")
    .at(-1)!;
  expect(post.status).toBe(201);
  await expect(confirm).toBeHidden({ timeout: 15_000 });
  await page.waitForURL("**/namespaces");
}

/**
 * Resolve a namespace's id by name, paging GET /namespaces with the page's
 * own ID token so the lookup reads through the real identity regardless of
 * how the native list paginates as namespaces accumulate across runs.
 */
async function resolveId(page: Page, name: string): Promise<string> {
  return page.evaluate(
    async ({ origin, token, name }) => {
      const headers = { Authorization: `Bearer ${token}` };
      let nextToken: string | null = null;
      do {
        const url = `${origin}/namespaces${
          nextToken ? `?nextToken=${encodeURIComponent(nextToken)}` : ""
        }`;
        const response = await fetch(url, { headers });
        if (!response.ok)
          throw new Error(`GET /namespaces -> ${response.status}`);
        const body = (await response.json()) as {
          namespaces?: { namespaceId?: string; name?: string }[];
          nextToken?: string;
        };
        const found = (body.namespaces ?? []).find((ns) => ns.name === name);
        if (found?.namespaceId) return found.namespaceId;
        nextToken = body.nextToken ?? null;
      } while (nextToken);
      throw new Error(`namespace ${name} not found in paginated list`);
    },
    { origin: apiOrigin, token: await pageIdToken(page), name },
  );
}

/** Escape a literal into a RegExp source (macOS-safe, no lookbehind). */
function escapeRe(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * The identity's true namespace total, read from the paginated native list
 * with the page's own ID token.
 */
async function countNamespacesAs(page: Page): Promise<number> {
  return page.evaluate(
    async ({ origin, token }) => {
      const headers = { Authorization: `Bearer ${token}` };
      let total = 0;
      let nextToken: string | null = null;
      do {
        const url = `${origin}/namespaces${
          nextToken ? `?nextToken=${encodeURIComponent(nextToken)}` : ""
        }`;
        const response = await fetch(url, { headers });
        if (!response.ok)
          throw new Error(`GET /namespaces -> ${response.status}`);
        const body = (await response.json()) as {
          namespaces?: unknown[];
          nextToken?: string;
        };
        total += body.namespaces?.length ?? 0;
        nextToken = body.nextToken ?? null;
      } while (nextToken);
      return total;
    },
    { origin: apiOrigin, token: await pageIdToken(page) },
  );
}

/**
 * Prove the native list (as the signed-in identity) shows the namespace.
 * The list fetches server pages lazily — only while the user sits on the
 * last loaded client page — and re-sorts as pages arrive, so the row's page
 * shifts under any fixed walk. Instead: read the identity's true total from
 * the paginated API, drive the UI to the last page until the heading count
 * reaches it (every server page loaded), then filter down to the row.
 */
async function expectListed(page: Page, displayName: string): Promise<void> {
  const row = page.getByRole("rowheader", {
    name: new RegExp(escapeRe(displayName), "i"),
  });
  const pageButtons = page.getByRole("button", {
    name: /^Page \d+ of all pages$/,
  });
  const heading = page.getByRole("heading", { name: /^Namespaces \(\d+\)/ });
  const total = await countNamespacesAs(page);
  for (let round = 0; round < 60; round += 1) {
    const count = Number(
      (await heading.textContent().catch(() => ""))?.match(/\((\d+)\)/)?.[1] ??
        -1,
    );
    if (count === total) break;
    const buttons = await pageButtons.all();
    if (buttons.length > 0) {
      await buttons[buttons.length - 1]
        .click({ timeout: 2_000 })
        .catch(() => undefined);
    }
    await page.waitForTimeout(500);
  }
  await expect
    .poll(
      async () =>
        Number(
          (await heading.textContent().catch(() => ""))?.match(
            /\((\d+)\)/,
          )?.[1] ?? -1,
        ),
      { timeout: 30_000 },
    )
    .toBe(total);
  await page
    .getByRole("searchbox", { name: /filter namespaces/i })
    .fill(displayName);
  const filteredButtons = await pageButtons.all();
  if (filteredButtons.length > 0) {
    await filteredButtons[0].click({ timeout: 2_000 }).catch(() => undefined);
  }
  await expect(row).toBeVisible({ timeout: 5_000 });
}

test("N03 native UI creates two namespaces and reads them back", async ({
  page,
}) => {
  const api = installApiAudit(page);
  const external = installExternalAudit(page);
  mkdirSync(evidenceDir, { recursive: true });

  await loginThroughKeycloak(page, adminUser);
  const run = crypto.randomUUID().slice(0, 8);
  const alpha = {
    displayName: `NNI UI Alpha ${run}`,
    name: `nni-ui-alpha-${run}`,
    language: "en",
    languageLabel: /English \(en\)/i,
  };
  const beta = {
    displayName: `NNI UI Beta ${run}`,
    name: `nni-ui-beta-${run}`,
    language: "ja",
    languageLabel: /Japanese \(ja\)/i,
  };

  // Alpha: the default English path end to end.
  await createNamespaceViaUi(page, api, alpha);
  await expectListed(page, alpha.displayName);
  await shot(page, "n03-alpha-listed");

  // Beta: the Japanese radio path through the same native form.
  await createNamespaceViaUi(page, api, beta);
  await expectListed(page, beta.displayName);

  const alphaId = await resolveId(page, alpha.name);
  const betaId = await resolveId(page, beta.name);
  expect(alphaId).not.toBe(betaId);

  // Detail: owner is the signed-in admin (native form derives it), language
  // as chosen, status active, and no Athena workgroup configured.
  for (const ns of [
    { ...alpha, id: alphaId, languageText: /English/i },
    { ...beta, id: betaId, languageText: /Japanese/i },
  ]) {
    await page.goto(`/namespaces/${ns.id}`);
    await expect(
      page.getByRole("heading", {
        name: new RegExp(ns.displayName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")),
      }),
    ).toBeVisible();
    // Owner/Language/Status render as summary key-value definitions; scope to
    // main so the banner user menu's hidden email span is not matched.
    const summary = page.getByRole("main");
    await expect(summary.getByText(adminEmail)).toBeVisible();
    await expect(summary.getByText(ns.languageText)).toBeVisible();
    await expect(summary.getByText(/^Active$/i)).toBeVisible();
    await shot(page, `n03-detail-${ns.name}`);
  }

  // Profile: one namespace-owner row per owned namespace; the new UUIDs
  // appear in the namespace column.
  await page.goto("/profile");
  const rolesTable = page.getByRole("table", { name: /your roles/i });
  await expect(rolesTable).toBeVisible();
  await expect(
    rolesTable.getByRole("rowheader", { name: "namespace-owner" }).first(),
  ).toBeVisible({ timeout: 15_000 });
  await expect(rolesTable.getByText(alphaId)).toBeVisible();
  await expect(rolesTable.getByText(betaId)).toBeVisible();
  await shot(page, "n03-profile");

  // Namespace switcher: the dropdown lists both new namespaces for the
  // signed-in identity (sorted by display name).
  await page.getByRole("button", { name: /namespace switcher/i }).click();
  await expect(
    page.getByRole("menuitem", { name: alpha.displayName }),
  ).toBeVisible();
  await expect(
    page.getByRole("menuitem", { name: beta.displayName }),
  ).toBeVisible();
  await shot(page, "n03-switcher");
  await page.keyboard.press("Escape");

  writeFileSync(
    manifestPath,
    JSON.stringify(
      {
        alpha: {
          name: alpha.name,
          displayName: alpha.displayName,
          language: alpha.language,
          owner: adminEmail,
          id: alphaId,
        },
        beta: {
          name: beta.name,
          displayName: beta.displayName,
          language: beta.language,
          owner: adminEmail,
          id: betaId,
        },
        apiOrigin,
      },
      null,
      2,
    ),
  );

  // The whole session stayed on loopback origins.
  expect(external.external).toEqual([]);
});

test("N04 native creation refusals: duplicate, invalid input, non-admin", async ({
  page,
}) => {
  const api = installApiAudit(page);
  const probe = {
    displayName: `NNI Duplicate Probe ${crypto.randomUUID().slice(0, 8)}`,
  };

  // Duplicate name: submitting the same machine name again is refused by the
  // service (ConflictError) and the form surfaces the native sentence.
  await loginThroughKeycloak(page, adminUser);
  await page.goto("/namespaces/create");
  await expect(
    page.getByRole("heading", { name: /create namespace/i }),
  ).toBeVisible();
  await page.getByLabel(/namespace name/i).fill(probe.displayName);
  await page.getByRole("button", { name: /create namespace/i }).click();
  await page
    .getByLabel(/confirm namespace language/i)
    .getByRole("button", { name: /confirm and create/i })
    .click();

  // First creation of the probe name must land (201) before the duplicate.
  await expect
    .poll(
      () =>
        api.exchanges.some(
          (e) => e.path === "/namespaces" && e.method === "POST",
        ),
      {
        timeout: 15_000,
      },
    )
    .toBe(true);
  const firstPost = api.exchanges.find(
    (e) => e.path === "/namespaces" && e.method === "POST",
  )!;
  expect(firstPost.status).toBe(201);
  await expect(page.getByLabel(/confirm namespace language/i)).toBeHidden({
    timeout: 15_000,
  });
  await page.waitForURL("**/namespaces");

  await page.goto("/namespaces/create");
  await page.getByLabel(/namespace name/i).fill(probe.displayName);
  await page.getByRole("button", { name: /create namespace/i }).click();
  await page
    .getByLabel(/confirm namespace language/i)
    .getByRole("button", { name: /confirm and create/i })
    .click();
  await expect
    .poll(
      () =>
        api.exchanges.filter(
          (e) => e.path === "/namespaces" && e.method === "POST",
        ).length,
      { timeout: 15_000 },
    )
    .toBe(2);
  expect(
    api.exchanges.filter(
      (e) => e.path === "/namespaces" && e.method === "POST",
    )[1]!.status,
  ).toBe(409);
  await expect(page.getByText(/already exists/i).first()).toBeVisible({
    timeout: 15_000,
  });
  await shot(page, "n04-duplicate-refused");

  // Invalid machine name: the native form derives it from the display name;
  // a display name without usable characters leaves nothing valid and the
  // form refuses client-side (no request at all).
  await page.goto("/namespaces/create");
  const postsBefore = api.exchanges.filter(
    (e) => e.path === "/namespaces" && e.method === "POST",
  ).length;
  await page.getByLabel(/namespace name/i).fill("!!!");
  await page.getByRole("button", { name: /create namespace/i }).click();
  await expect(
    page.getByText(/must start with a lowercase letter/i).first(),
  ).toBeVisible();
  expect(
    api.exchanges.filter((e) => e.path === "/namespaces" && e.method === "POST")
      .length,
  ).toBe(postsBefore);
  await shot(page, "n04-invalid-name-refused");

  // Non-platform-admin creation: the native console offers the create entry
  // to every authenticated user, but the service refuses the write (403) and
  // the form surfaces the native explicit-deny sentence without creating
  // anything.
  await signOut(page);
  await loginThroughKeycloak(page, outsiderUser);
  await page.goto("/namespaces/create");
  await page.getByLabel(/namespace name/i).fill("NNI Outsider Probe");
  await page.getByRole("button", { name: /create namespace/i }).click();
  await page
    .getByLabel(/confirm namespace language/i)
    .getByRole("button", { name: /confirm and create/i })
    .click();
  await expect
    .poll(
      async () => {
        const posts = api.exchanges.filter(
          (e) => e.path === "/namespaces" && e.method === "POST",
        );
        return posts.length > 0 && posts.at(-1)!.status === 403;
      },
      { timeout: 15_000 },
    )
    .toBe(true);
  await expect(page.getByText(/explicit deny/i).first()).toBeVisible({
    timeout: 15_000,
  });
  await shot(page, "n04-outsider-refused");

  // The outsider's own namespace list stays empty of the refused name. The
  // native empty list renders a heading instead of a named table.
  await page.goto("/namespaces");
  await expect(
    page.getByRole("heading", { name: /^namespaces/i }),
  ).toBeVisible();
  await expect(page.getByText(/NNI Outsider Probe/i)).toHaveCount(0);
});
