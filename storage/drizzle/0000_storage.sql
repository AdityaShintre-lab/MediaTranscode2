CREATE TABLE IF NOT EXISTS processor (id INTEGER PRIMARY KEY CHECK (id = 1), epoch TEXT NOT NULL);
--> statement-breakpoint
INSERT OR IGNORE INTO processor (id, epoch) VALUES (1, '');
--> statement-breakpoint
CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, record TEXT NOT NULL);
--> statement-breakpoint
CREATE TABLE IF NOT EXISTS files (
    key TEXT PRIMARY KEY,
    version TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    metadata TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('uploading','ready','deleting')),
    updated_at INTEGER NOT NULL
);
--> statement-breakpoint
CREATE TABLE IF NOT EXISTS parts (
    key TEXT NOT NULL REFERENCES files(key) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    sha TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    ready INTEGER NOT NULL DEFAULT 0 CHECK (ready IN (0,1)),
    PRIMARY KEY (key, idx)
);
--> statement-breakpoint
CREATE INDEX IF NOT EXISTS files_updated ON files(updated_at);
