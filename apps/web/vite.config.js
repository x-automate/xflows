import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

function findPackage(name) {
  let dir = path.dirname(fileURLToPath(import.meta.url));
  for (let i = 0; i < 8; i += 1) {
    const candidate = path.join(dir, "packages", name);
    if (existsSync(candidate)) return candidate;
    const parent = path.dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  throw new Error(`packages/${name} not found from vite.config.js`);
}

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@xflows-catalog": findPackage("xflows-catalog"),
      "@xflows-spec": findPackage("workflow-spec"),
    },
  },
  server: {
    port: 10120,
    fs: {
      allow: ["..", "../.."],
    },
  },
});
