-- Bind outbox rows to the verified chat target and fence claim/ack races.
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS chat_id TEXT NOT NULL DEFAULT '';
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS claim_token TEXT NOT NULL DEFAULT '';
