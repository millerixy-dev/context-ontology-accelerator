// Mermaid uses a DOM for text sanitization even when parsing without rendering.
import { readFileSync } from "node:fs";
import { Window } from "happy-dom";

globalThis.window = new Window();
globalThis.document = window.document;
const { default: mermaid } = await import("mermaid");
mermaid.initialize({ startOnLoad: false, securityLevel: "strict" });

const results = [];
for (const source of JSON.parse(readFileSync(0, "utf8"))) {
  try {
    const { diagramType } = await mermaid.parse(source);
    results.push({ diagramType });
  } catch (error) {
    results.push({ error: String(error.message).split("\n")[0] });
  }
}
process.stdout.write(JSON.stringify(results));
