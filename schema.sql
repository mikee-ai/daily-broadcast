CREATE TABLE IF NOT EXISTS subscribers (
  email TEXT PRIMARY KEY,
  first_name TEXT,
  last_name TEXT,
  source TEXT,
  subscribed_at TEXT DEFAULT CURRENT_TIMESTAMP,
  unsubscribed_at TEXT,
  bounced_at TEXT,
  complained_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_sendable
  ON subscribers(email)
  WHERE unsubscribed_at IS NULL
    AND bounced_at IS NULL
    AND complained_at IS NULL;
