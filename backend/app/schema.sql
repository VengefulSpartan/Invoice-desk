-- Reference data: shared by every visitor and never changed by the app.
CREATE TABLE IF NOT EXISTS suppliers (
  id int PRIMARY KEY, name text NOT NULL, gstin text NOT NULL UNIQUE,
  bank_account text NOT NULL, email text NOT NULL);
CREATE TABLE IF NOT EXISTS purchase_orders (
  number text PRIMARY KEY, supplier_id int NOT NULL REFERENCES suppliers,
  ordered_on date NOT NULL, approved_by text);
CREATE TABLE IF NOT EXISTS po_lines (
  po_number text REFERENCES purchase_orders, item_code text, description text NOT NULL,
  quantity numeric NOT NULL, unit_price numeric NOT NULL, gst_rate numeric NOT NULL,
  received numeric NOT NULL DEFAULT 0,          -- from the delivery record
  PRIMARY KEY (po_number, item_code));

-- Each visitor gets a private workspace that is deleted after a day.
CREATE TABLE IF NOT EXISTS workspaces (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS invoices (
  id bigserial PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces ON DELETE CASCADE,
  filename text NOT NULL, mime text NOT NULL,
  sample text,                                  -- name of a built-in file, or
  file_key text,                                -- where the uploaded file is stored
  reader text,                                  -- gemini, rules or sample; empty until it is read
  data jsonb NOT NULL,                          -- current values, after corrections
  read_data jsonb NOT NULL,                          -- what the reader returned, never changed
  unverified jsonb NOT NULL DEFAULT '[]',       -- fields not found in the document text
  status text NOT NULL CHECK (status IN
    ('reading','failed','review','ready','waiting','approved','rejected','exported')),
  reading_since timestamptz NOT NULL DEFAULT now(),
  read_error text,                              -- shown to the user when reading failed
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (sample IS NOT NULL OR file_key IS NOT NULL));
CREATE INDEX IF NOT EXISTS invoices_by_workspace ON invoices (workspace_id, id);
CREATE TABLE IF NOT EXISTS problems (
  id bigserial PRIMARY KEY,
  invoice_id bigint NOT NULL REFERENCES invoices ON DELETE CASCADE,
  code text NOT NULL, severity text NOT NULL, title text NOT NULL, detail text NOT NULL,
  suggestion text NOT NULL, field text, impact numeric NOT NULL,
  can_accept boolean NOT NULL, needs_manager boolean NOT NULL,
  accepted_by text, accepted_reason text);
CREATE INDEX IF NOT EXISTS problems_by_invoice ON problems (invoice_id);

-- Each row stores the hash of the row before it, so an edited or missing row can be detected.
CREATE TABLE IF NOT EXISTS audit_log (
  id bigserial PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces ON DELETE CASCADE,
  invoice_id bigint, at timestamptz NOT NULL, actor text NOT NULL, action text NOT NULL,
  detail jsonb NOT NULL, prev_hash text NOT NULL, hash text NOT NULL);
CREATE INDEX IF NOT EXISTS audit_by_workspace ON audit_log (workspace_id, id);

-- Stand-in for the accounting system. UNIQUE means one invoice can never be posted twice.
CREATE TABLE IF NOT EXISTS erp_postings (
  id bigserial PRIMARY KEY,
  invoice_id bigint NOT NULL UNIQUE REFERENCES invoices ON DELETE CASCADE,
  voucher jsonb NOT NULL, posted_at timestamptz NOT NULL DEFAULT now());

-- No foreign key: spending must still count after a workspace is deleted.
CREATE TABLE IF NOT EXISTS ai_usage (
  id bigserial PRIMARY KEY, workspace_id uuid, at timestamptz NOT NULL DEFAULT now(),
  step text NOT NULL, model text NOT NULL,
  input_tokens int NOT NULL, output_tokens int NOT NULL, cost_usd numeric NOT NULL);
CREATE INDEX IF NOT EXISTS usage_by_time ON ai_usage (at);
CREATE TABLE IF NOT EXISTS chat_messages (
  id bigserial PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces ON DELETE CASCADE,
  role text NOT NULL CHECK (role IN ('user','assistant')), body text NOT NULL);
CREATE TABLE IF NOT EXISTS upload_events (at timestamptz NOT NULL DEFAULT now(), workspace_id uuid NOT NULL);
