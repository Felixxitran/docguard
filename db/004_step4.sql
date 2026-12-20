-- =====================================================================
-- DocGuard étape 4 : revue humaine + drapeaux de sécurité
-- À exécuter UNE fois par le superuser, APRÈS 001..003.
-- =====================================================================

-- Alertes de sécurité détectées pendant l'analyse (tentatives d'injection, sortie suspecte...)
ALTER TABLE document_analyses
  ADD COLUMN security_flags jsonb NOT NULL DEFAULT '[]'::jsonb;

-- Permet à analysis_reviews de garantir que l'analyse appartient au MÊME client
ALTER TABLE document_analyses ADD CONSTRAINT document_analyses_id_tenant_uq UNIQUE (id, tenant_id);

-- Décisions humaines : historique complet, jamais modifié ni supprimé
CREATE TABLE analysis_reviews (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     uuid NOT NULL REFERENCES tenants(id),
  document_id   uuid NOT NULL,
  analysis_id   uuid NOT NULL,
  reviewer_id   uuid NOT NULL REFERENCES users(id),
  decision      text NOT NULL CHECK (decision IN ('approved', 'corrected', 'rejected')),
  final_result  jsonb,                       -- résultat validé par l'humain (NULL si rejeté)
  comment       text CHECK (length(comment) <= 2000),
  created_at    timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (document_id, tenant_id) REFERENCES documents (id, tenant_id) ON DELETE CASCADE,
  FOREIGN KEY (analysis_id, tenant_id) REFERENCES document_analyses (id, tenant_id),
  CHECK ((decision = 'rejected') = (final_result IS NULL))
);
CREATE INDEX analysis_reviews_doc_idx ON analysis_reviews (tenant_id, document_id, created_at DESC);

ALTER TABLE analysis_reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE analysis_reviews FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON analysis_reviews
  USING (tenant_id = current_tenant()) WITH CHECK (tenant_id = current_tenant());
GRANT SELECT, INSERT ON analysis_reviews TO app_user;   -- ajout seulement : chaque décision est conservée
