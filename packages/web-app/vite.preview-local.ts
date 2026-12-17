import path from "node:path";
import { defineConfig } from "vite";
import base from "./vite.config";

const origin = "http://localhost:5174";
const namespaces = ["Retail", "Logistics"].map((displayName, index) => ({
  namespaceId: `00000000-0000-4000-8000-00000000000${index + 1}`,
  name: displayName.toLowerCase(),
  displayName,
  language: "en",
  status: "ACTIVE",
  sourceCount: 1,
}));

function lookup(route: string) {
  if (route === "/namespaces") return { namespaces };
  for (const ns of namespaces) {
    const root = `/namespaces/${ns.namespaceId}`;
    if (route === root) return { namespace: ns };
    const source = {
      sourceId: ns.namespaceId.replace(/^0/, "1"),
      namespaceId: ns.namespaceId,
      name: ns.name === "retail" ? "Store orders" : "Warehouse inventory",
      sourceType: "DATABASE",
      sourceSubType: "GLUE",
      status: "READY",
    };
    if (route === root + "/sources") return { items: [source] };
    if (route === root + "/sources/" + source.sourceId) return { source };
  }
}

export default defineConfig(({ command }) => {
  if (command !== "serve") throw new Error("Preview is for local development only");
  return {
    resolve: {
      alias: {
        "@auth/index": path.resolve(__dirname, "preview-auth.ts"),
        ...base.resolve?.alias,
        "@auth": path.resolve(__dirname, "preview-auth.ts"),
      },
    },
    server: {
      host: "localhost",
      port: 5174,
      strictPort: true,
      headers: { "Content-Security-Policy": "connect-src 'self' ws://localhost:5174" },
    },
    plugins: [
      base.plugins,
      {
        name: "coa-local-preview",
        configureServer(server) {
          server.middlewares.use((req, res, next) => {
            const route = new URL(req.url ?? "/", origin).pathname;
            const config = route === "/runtime-config.json";
            if (!config && !route.startsWith("/preview-api/")) return next();
            res.setHeader("Content-Type", "application/json");
            res.setHeader("Cache-Control", "no-store");
            if (req.method !== "GET") {
              res.statusCode = 405;
              return res.end(JSON.stringify({ message: "Read-only preview" }));
            }
            const result = config
              ? {
                  region: "us-east-1",
                  authority: origin + "/LOCAL",
                  clientId: "preview",
                  apiEndpoint: origin + "/preview-api",
                  version: "local-preview",
                }
              : lookup(route.slice("/preview-api".length));
            if (!result) res.statusCode = 404;
            res.end(JSON.stringify(result ?? { message: "Unavailable in preview" }));
          });
        },
      },
    ],
  };
});
