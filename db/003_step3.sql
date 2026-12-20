-- =====================================================================
-- DocGuard étape 3 : couche LLM (analyses, journal d'usage, budgets)
-- À exécuter UNE fois par le superuser, APRÈS init.sql et 002_step2.sql.
-- =====================================================================

ALTER TABLE documents
  ADD COLUMN analysis_status text NOT NULL DEFAULT 'none'
      CHECK (analysis_status IN ('none','queued','running','done','failed','budget_exceeded')),
  ADD COLUMN analysis_error  text;   -- code court, jamais de contenu

-- Résultats d'analyse : on garde l'historique (la plus récente fait foi)
CREATE TABLE document_analyses (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL REFERENCES tenants(id),
  document_id      uuid NOT NULL,
  result           jsonb NOT NULL,
  provider         text NOT NULL,
  model            text NOT NULL,
  prompt_version   text NOT NULL,
  input_tokens     integer NOT NULL,
  output_tokens    integer NOT NULL,
  cost_micros      bigint  NOT NULL,       -- micro-dollars US (1 000 000 = 1 $)
  truncated        boolean NOT NULL DEFAULT false,
  needs_human_review boolean NOT NULL DEFAULT false,
  created_at       timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (document_id, tenant_id) REFERENCES documents (id, tenant_id) ON DELETE CASCADE
);
CREATE INDEX document_analyses_doc_idx ON document_analyses (tenant_id, document_id, created_at DESC);

-- Journal de CHAQUE appel au modèle (succès, erreurs, sorties invalides) : sert à la facturation et à l'audit
CREATE TABLE llm_usage (
  id             bigserial PRIMARY KEY,
  tenant_id      uuid NOT NULL REFERENCES tenants(id),
  document_id    uuid,
  provider       text NOT NULL,
  model          text NOT NULL,
  status         text NOT NULL CHECK (status IN ('ok','error','invalid_output')),
  error_code     text,
  input_tokens   integer NOT NULL DEFAULT 0,
  output_tokens  integer NOT NULL DEFAULT 0,
  cost_micros    bigint  NOT NULL DEFAULT 0,
  latency_ms     integer NOT NULL DEFAULT 0,
  created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX llm_usage_tenant_idx ON llm_usage (tenant_id, created_at DESC);

-- Plafond mensuel par client (si absent : valeur par défaut de la configuration)
CREATE TABLE tenant_budgets (
  tenant_id            uuid PRIMARY KEY REFERENCES tenants(id),
  monthly_limit_micros bigint NOT NULL CHECK (monthly_limit_micros >= 0),
  updated_at           timestamptz NOT NULL DEFAULT now()
);

-- Dépenses du mois (réservées puis ajustées). Une ligne par client et par mois.
CREATE TABLE tenant_spend (
  tenant_id     uuid NOT NULL REFERENCES tenants(id),
  month         date NOT NULL,
  spent_micros  bigint NOT NULL DEFAULT 0 CHECK (spent_micros >= 0),
  PRIMARY KEY (tenant_id, month)
);

ALTER TABLE document_analyses ENABLE ROW LEVEL SECURITY; ALTER TABLE document_analyses FORCE ROW LEVEL SECURITY;
ALTER TABLE llm_usage         ENABLE ROW LEVEL SECURITY; ALTER TABLE llm_usage         FORCE ROW LEVEL SECURITY;
ALTER TABLE tenant_budgets    ENABLE ROW LEVEL SECURITY; ALTER TABLE tenant_budgets    FORCE ROW LEVEL SECURITY;
ALTER TABLE tenant_spend      ENABLE ROW LEVEL SECURITY; ALTER TABLE tenant_spend      FORCE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON document_analyses USING (tenant_id = current_tenant()) WITH CHECK (tenant_id = current_tenant());
CREATE POLICY tenant_isolation ON llm_usage         USING (tenant_id = current_tenant()) WITH CHECK (tenant_id = current_tenant());
CREATE POLICY tenant_isolation ON tenant_budgets    USING (tenant_id = current_tenant()) WITH CHECK (tenant_id = current_tenant());
CREATE POLICY tenant_isolation ON tenant_spend      USING (tenant_id = current_tenant()) WITH CHECK (tenant_id = current_tenant());

GRANT SELECT, INSERT         ON document_analyses TO app_user;   -- historique : pas d'UPDATE/DELETE
GRANT SELECT, INSERT         ON llm_usage         TO app_user;   -- journal : ajout seulement
GRANT SELECT, INSERT, UPDATE ON tenant_budgets    TO app_user;
GRANT SELECT, INSERT, UPDATE ON tenant_spend      TO app_user;
GRANT USAGE ON SEQUENCE llm_usage_id_seq TO app_user;
