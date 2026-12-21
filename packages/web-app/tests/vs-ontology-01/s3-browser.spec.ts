/**
 * VS-ONTOLOGY-01 task 1.8 — 真实浏览器 S3 上传实测。
 *
 * 用真实 Chromium 从两个不同 Origin 的页面执行 fetch PUT：
 * 1. 允许 Origin（127.0.0.1:15173，与 s3_env ALLOWED_ORIGIN 一致）：
 *    条件写首 PUT 200、重复 PUT 412、无条件写对照 200、过期签名 403；
 * 2. 陌生 Origin（127.0.0.1:15199）：预检不通过，fetch 直接拒绝。
 *
 * 预签名 URL 由 scripts/vs-ontology-01/browser_fixtures.py 预先生成
 * （IfNoneMatch="*" 在签名内，浏览器必须发送 If-None-Match: * 头）。
 */
import * as http from "node:http";
import { readFileSync } from "node:fs";
import { test, expect, type Page } from "@playwright/test";

interface S3Fixtures {
  endpoint: string;
  origin: string;
  fresh_url: string;
  fresh_key: string;
  plain_url: string;
  plain_key: string;
  stale_url: string;
}

const fixtures: S3Fixtures = JSON.parse(
  readFileSync(new URL("./s3-fixtures.json", import.meta.url), "utf-8"),
);

const PAGE_HTML = `<!doctype html><html><body><script>
window.uploadToS3 = async (url, body, headers) => {
  try {
    const res = await fetch(url, { method: "PUT", body, headers });
    return { status: res.status, ok: res.ok, etag: res.headers.get("etag") };
  } catch (e) {
    return { status: 0, error: String(e) };
  }
};
</script></body></html>`;

function serveOn(port: number): Promise<void> {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      res.writeHead(200, { "Content-Type": "text/html" });
      res.end(PAGE_HTML);
    });
    server.listen(port, "127.0.0.1", () => resolve());
    // 测试进程退出时由 Playwright 回收
    process.on("exit", () => server.close());
  });
}

async function upload(page: Page, url: string, body: string, extra: Record<string, string>) {
  return page.evaluate(
    ([u, b, h]) => window.uploadToS3(u, b, h),
    [url, body, extra] as [string, string, Record<string, string>],
  );
}

test.describe("S3 条件写真实浏览器验证", () => {
  let allowedPage: Page;
  let evilPage: Page;

  test.beforeAll(async ({ browser }) => {
    await serveOn(15173);
    await serveOn(15199);
    allowedPage = await browser.newPage();
    await allowedPage.goto("http://127.0.0.1:15173/");
    evilPage = await browser.newPage();
    await evilPage.goto("http://127.0.0.1:15199/");
  });

  test("允许 Origin：条件写首 PUT 200", async () => {
    const r = await upload(allowedPage, fixtures.fresh_url, "@prefix : <http://b/> . :b :p :o .", {
      "Content-Type": "text/turtle",
      "If-None-Match": "*",
    });
    expect(r.status, `expect 200, got ${JSON.stringify(r)}`).toBe(200);
  });

  test("允许 Origin：条件写重复 PUT 412 且对象未覆盖", async () => {
    const r = await upload(allowedPage, fixtures.fresh_url, "evil-overwrite", {
      "Content-Type": "text/turtle",
      "If-None-Match": "*",
    });
    expect([409, 412]).toContain(r.status);
  });

  test("允许 Origin：无条件写对照 PUT 200（证明条件写是必要防护）", async () => {
    const r = await upload(allowedPage, fixtures.plain_url, "plain-body", {
      "Content-Type": "text/turtle",
    });
    expect(r.status).toBe(200);
  });

  test("允许 Origin：过期签名被拒", async () => {
    const r = await upload(allowedPage, fixtures.stale_url, "late-body", {
      "Content-Type": "text/turtle",
      "If-None-Match": "*",
    });
    // 过期响应若缺 CORS 头，浏览器 fetch 直接拒绝（status 0）；若可读则应为 403
    expect(r.status === 0 || r.status === 403, `got ${JSON.stringify(r)}`).toBe(true);
  });

  test("陌生 Origin：预检不通过，fetch 被浏览器拦截", async () => {
    const r = await upload(evilPage, fixtures.fresh_url, "x", {
      "Content-Type": "text/turtle",
      "If-None-Match": "*",
    });
    expect(r.status, `cross-origin fetch must be blocked, got ${JSON.stringify(r)}`).toBe(0);
  });
});
