import { Miniflare, Log, LogLevel, convertV4MiniflareOptions } from "miniflare";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
export const secret = "storage-test-secret-".repeat(4);
export async function startStorage(options = {}) {
  const mf = new Miniflare(convertV4MiniflareOptions({
    modules: true, scriptPath: fileURLToPath(new URL("../worker.mjs", import.meta.url)),
    compatibilityDate: "2026-12-01", host: "127.0.0.1",
    d1Databases: {DB: "mediatranscode-db"}, r2Buckets: {MEDIA: "mediatranscode-media"},
    bindings: {STORAGE_SECRET: secret}, log: new Log(LogLevel.ERROR),
    ...options,
  }));
  const db = await mf.getD1Database("DB");
  const migration = await readFile(new URL("../drizzle/0000_storage.sql", import.meta.url), "utf8");
  for (const statement of migration.split("--> statement-breakpoint")) await db.prepare(statement.trim().replace(/;$/, "")).run();
  return mf;
}
