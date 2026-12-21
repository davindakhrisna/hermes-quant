-- One-shot bootstrap marker for deterministic first-setup seeding.
CREATE TABLE IF NOT EXISTS bootstrap_markers (
  name         TEXT PRIMARY KEY,
  completed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
