CREATE TABLE IF NOT EXISTS users (
  uid TEXT PRIMARY KEY,
  chat_id TEXT,
  lead_min INTEGER DEFAULT 60,
  digest INTEGER DEFAULT 1,
  digest_hour INTEGER DEFAULT 9,
  last_digest TEXT DEFAULT '',
  undo_task INTEGER,
  undo_due TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uid TEXT NOT NULL,
  title TEXT NOT NULL,
  notes TEXT DEFAULT '',
  due TEXT,
  has_time INTEGER DEFAULT 0,
  lead_min INTEGER,
  repeat TEXT DEFAULT '',
  done INTEGER DEFAULT 0,
  pre_sent INTEGER DEFAULT 0,
  due_sent INTEGER DEFAULT 0,
  created_at TEXT,
  done_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_uid ON tasks(uid, done);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(done, due);
CREATE TABLE IF NOT EXISTS history (uid TEXT PRIMARY KEY, messages TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS processed (update_id INTEGER PRIMARY KEY);
