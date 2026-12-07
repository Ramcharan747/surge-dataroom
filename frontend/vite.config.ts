import react from "@vitejs/plugin-react";
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { defineConfig, Plugin } from "vite";

/** Stamps the service worker with this build's id (a hash of the built page), so each deploy installs a
 *  new worker that clears the caches of the old one (public/sw.js). */
const stampWorker = (): Plugin => {
  let out = "dist";
  return {
    name: "vdr-stamp-sw", apply: "build",
    configResolved(c) { out = c.build.outDir; },
    closeBundle() {
      const page = readFileSync(join(out, "index.html")), sw = join(out, "sw.js");
      const id = createHash("sha256").update(page).digest("hex").slice(0, 12);
      writeFileSync(sw, readFileSync(sw, "utf8").replace("__VDR_BUILD__", id));
    },
  };
};

export default defineConfig({ plugins: [react(), stampWorker()], build: { outDir: "dist", sourcemap: false } });
