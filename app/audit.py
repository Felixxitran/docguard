from uuid import UUID

from sqlalchemy.orm import Session

from .models import AuditLog


def record(session: Session, *, tenant_id: UUID, user_id: UUID | None, action: str,
           resource_type: str | None = None, resource_id: UUID | None = None) -> None:
    session.add(AuditLog(tenant_id=tenant_id, user_id=user_id, action=action,
                         resource_type=resource_type, resource_id=resource_id))
