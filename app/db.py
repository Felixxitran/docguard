from contextlib import contextmanager
from typing import Iterator
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=10, max_overflow=10)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


@contextmanager
def tenant_session(tenant_id: UUID) -> Iterator[Session]:
    """Ouvre une transaction liée à UN client.

    set_config(..., true) = valable seulement pour cette transaction.
    PostgreSQL applique ensuite la RLS : impossible de lire/écrire
    les lignes d'un autre client, même si le code applicatif oublie un filtre.
    Commit automatique à la sortie, rollback en cas d'exception.
    """
    with SessionLocal() as session, session.begin():
        session.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_id)}
        )
        yield session
