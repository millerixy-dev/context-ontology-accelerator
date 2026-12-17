import assert from "node:assert/strict";
import test from "node:test";

const origin = "http://localhost:5174";
test("local preview serves fixtures and rejects mutations", async () => {
  const config = await (await fetch(origin + "/runtime-config.json")).json();
  assert.equal(config.apiEndpoint, origin + "/preview-api");
  assert.equal(config.authority, origin + "/LOCAL");
  const url = config.apiEndpoint + "/namespaces";
  const { namespaces } = await (await fetch(url)).json();
  assert.deepEqual(namespaces.map((ns) => ns.name), ["retail", "logistics"]);
  for (const ns of namespaces) {
    const response = await fetch(url + "/" + ns.namespaceId + "/sources");
    const { items } = await response.json();
    assert.equal(items.length, ns.sourceCount);
    assert.equal(items[0].namespaceId, ns.namespaceId);
  }
  assert.equal((await fetch(url, { method: "POST" })).status, 405);
});
