-- =====================================================================
-- DocGuard étape 2 : extraction asynchrone
-- À exécuter UNE fois par le superuser, APRÈS db/init.sql.
-- =====================================================================

-- 1) Suivi du traitement sur les documents
ALTER TABLE documents
  ADD COLUMN page_count   integer,
  ADD COLUMN error        text,                       -- code court (ex: encrypted_pdf), jamais de contenu
  ADD COLUMN attempts     integer NOT NULL DEFAULT 0,
  ADD COLUMN extracted_at timestamptz;

ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_status_check;
ALTER TABLE documents ADD CONSTRAINT documents_status_check
  CHECK (status IN ('uploaded','queued','processing','extracted','reviewed','failed'));

-- Clé composite : permet à une table enfant de garantir que son tenant_id
-- est le MÊME que celui du document parent (impossible de mélanger deux clients).
ALTER TABLE documents ADD CONSTRAINT documents_id_tenant_uq UNIQUE (id, tenant_id);

-- 2) Texte extrait, une ligne par page (utile pour découper et citer en étape 3)
CREATE TABLE document_pages (
  id           bigserial PRIMARY KEY,
  tenant_id    uuid    NOT NULL REFERENCES tenants(id),
  document_id  uuid    NOT NULL,
  page_number  integer NOT NULL CHECK (page_number >= 1),
  text         text    NOT NULL,
  char_count   integer NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (document_id, page_number),
  FOREIGN KEY (document_id, tenant_id) REFERENCES documents (id, tenant_id) ON DELETE CASCADE
);
CREATE INDEX document_pages_tenant_doc_idx ON document_pages (tenant_id, document_id);

ALTER TABLE document_pages ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_pages FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON document_pages
  USING (tenant_id = current_tenant()) WITH CHECK (tenant_id = current_tenant());

-- DELETE nécessaire pour re-extraire un document (idempotence) ; l'audit reste en ajout seulement.
GRANT SELECT, INSERT, DELETE ON document_pages TO app_user;
GRANT USAGE ON SEQUENCE document_pages_id_seq TO app_user;
