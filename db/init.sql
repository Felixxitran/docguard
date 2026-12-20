-- =====================================================================
-- DocGuard : schéma + isolation multi-clients (Row-Level Security)
-- Exécuté UNE fois par le superuser. L'application se connecte avec
-- app_user, qui n'est ni superuser ni propriétaire des tables, donc
-- les politiques RLS s'appliquent toujours à elle.
-- =====================================================================

CREATE ROLE app_user LOGIN PASSWORD 'app_password_change_me'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;

-- Le tenant courant est fixé par l'API, par transaction :
--   select set_config('app.tenant_id', '<uuid>', true);
-- Si rien n'est fixé -> NULL -> aucune ligne visible (échec sécurisé).
CREATE FUNCTION current_tenant() RETURNS uuid
LANGUAGE sql STABLE AS
$$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$;

CREATE TABLE tenants (
  id          uuid PRIMARY KEY,
  name        text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE users (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      uuid NOT NULL REFERENCES tenants(id),
  email          text NOT NULL,
  password_hash  text NOT NULL,
  role           text NOT NULL CHECK (role IN ('admin','reviewer','viewer')),
  created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX users_email_uq ON users (lower(email));
CREATE INDEX users_tenant_idx ON users (tenant_id);

CREATE TABLE documents (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     uuid NOT NULL REFERENCES tenants(id),
  uploaded_by   uuid NOT NULL REFERENCES users(id),
  filename      text NOT NULL,
  content_type  text NOT NULL,
  size_bytes    bigint NOT NULL,
  sha256        text NOT NULL,
  storage_key   text NOT NULL,
  status        text NOT NULL DEFAULT 'uploaded'
                CHECK (status IN ('uploaded','processing','extracted','reviewed','failed')),
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX documents_tenant_created_idx ON documents (tenant_id, created_at DESC);

-- Journal d'audit : ajout seulement (pas d'UPDATE ni de DELETE accordé)
CREATE TABLE audit_log (
  id             bigserial PRIMARY KEY,
  tenant_id      uuid NOT NULL REFERENCES tenants(id),
  user_id        uuid,
  action         text NOT NULL,
  resource_type  text,
  resource_id    uuid,
  created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_tenant_idx ON audit_log (tenant_id, created_at DESC);

-- ---- RLS : activée ET forcée (même le propriétaire est soumis) --------
ALTER TABLE tenants   ENABLE ROW LEVEL SECURITY;  ALTER TABLE tenants   FORCE ROW LEVEL SECURITY;
ALTER TABLE users     ENABLE ROW LEVEL SECURITY;  ALTER TABLE users     FORCE ROW LEVEL SECURITY;
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;  ALTER TABLE documents FORCE ROW LEVEL SECURITY;
ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;  ALTER TABLE audit_log FORCE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON tenants
  USING (id = current_tenant()) WITH CHECK (id = current_tenant());
CREATE POLICY tenant_isolation ON users
  USING (tenant_id = current_tenant()) WITH CHECK (tenant_id = current_tenant());
CREATE POLICY tenant_isolation ON documents
  USING (tenant_id = current_tenant()) WITH CHECK (tenant_id = current_tenant());
CREATE POLICY tenant_isolation ON audit_log
  USING (tenant_id = current_tenant()) WITH CHECK (tenant_id = current_tenant());

-- ---- Droits minimaux (principe du moindre privilège) -------------------
GRANT SELECT, INSERT          ON tenants   TO app_user;
GRANT SELECT, INSERT          ON users     TO app_user;
GRANT SELECT, INSERT, UPDATE  ON documents TO app_user;
GRANT SELECT, INSERT          ON audit_log TO app_user;
GRANT USAGE ON SEQUENCE audit_log_id_seq TO app_user;

-- ---- Connexion : on ne connaît pas encore le tenant ---------------------
-- Fonction SECURITY DEFINER (exécutée avec les droits du propriétaire,
-- qui contourne la RLS) limitée à UNE recherche par email.
CREATE FUNCTION auth_lookup_user(p_email text)
RETURNS TABLE (id uuid, tenant_id uuid, password_hash text, role text)
LANGUAGE sql SECURITY DEFINER SET search_path = public AS
$$ SELECT u.id, u.tenant_id, u.password_hash, u.role
   FROM users u WHERE lower(u.email) = lower(p_email) $$;
REVOKE ALL ON FUNCTION auth_lookup_user(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_lookup_user(text) TO app_user;
