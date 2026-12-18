import { defineConfig } from "vite";
import { cp, mkdir, readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL(".", import.meta.url));
const dist = resolve(root, "dist");
const preview = process.env.MEDIATRANSCODE_PREVIEW === "1" || process.env.VERCEL_ENV === "preview";
const rawPreviewApi = preview ? process.env.MEDIATRANSCODE_PREVIEW_API_BASE || "" : "";
const sameOriginPreview = preview && process.env.MEDIATRANSCODE_PREVIEW_SAME_ORIGIN === "1";
if (sameOriginPreview && rawPreviewApi) throw new Error("Choose either a same-origin gateway or a separate staging URL.");
const previewUrl = rawPreviewApi ? new URL(rawPreviewApi) : null;
if (previewUrl && (previewUrl.protocol !== "https:" || previewUrl.username || previewUrl.password ||
    previewUrl.pathname !== "/" || previewUrl.search || previewUrl.hash ||
    ["mediatranscode2-api.onrender.com", "mediatranscode.vercel.app", "mediatranscode2.vercel.app"].includes(previewUrl.hostname))) {
  throw new Error("Use a separate HTTPS staging origin, never the production API.");
}
const previewApi = previewUrl?.origin || "";
const serverPreview = Boolean(previewApi || sameOriginPreview);

export default defineConfig({
  root,
  publicDir: false,
  build: {
    outDir: dist,
    emptyOutDir: true,
    target: "esnext",
    rolldownOptions: {
      input: {
        script: resolve(root, "script.js"),
        "js/intro-entry": resolve(root, "js/intro-entry.js"),
      },
      output: {
        entryFileNames: "assets/[name].js",
        chunkFileNames: "assets/chunks/[name]-[hash].js",
        assetFileNames: "assets/[name]-[hash][extname]",
      },
    },
  },
  worker: { format: "es" },
  plugins: [{
    name: "preserve-media-workspace",
    async closeBundle() {
      const assets = resolve(dist, "assets");
      await mkdir(assets, { recursive: true });
      for (const file of ["index.html", "privacy.html", "terms.html", "compress-video-to-size.html", "robots.txt", "sitemap.xml"]) {
        await cp(resolve(root, file), resolve(dist, file));
      }
      for (const file of ["style.css", "cinema.css", "fonts", "media", "vendor"]) {
        await cp(resolve(root, file), resolve(assets, file), { recursive: true });
      }
      const config = preview ? [
        `window.MEDIATRANSCODE_API_BASE = ${JSON.stringify(previewApi)};`,
        "window.MEDIATRANSCODE_PREVIEW = true;",
        `window.MEDIATRANSCODE_BROWSER_ONLY = ${!serverPreview};`,
        `window.MEDIATRANSCODE_RESUMABLE = ${Boolean(serverPreview && process.env.MEDIATRANSCODE_RESUMABLE === "1")};`,
        "window.MEDIATRANSCODE_ANALYTICS_ALLOWED = false;",
        "window.MEDIATRANSCODE_GOATCOUNTER_SITE = '';",
      ].join("\n") : await readFile(resolve(root, "config.js"), "utf8");
      await writeFile(resolve(assets, "config.js"), config);
      if (preview) await writeFile(resolve(dist, "robots.txt"), "User-agent: *\nDisallow: /\n");
    },
  }],
  preview: {
    proxy: preview ? undefined : { "/api": "http://127.0.0.1:8000" },
  },
});
