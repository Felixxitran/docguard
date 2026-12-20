from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit
from ..db import SessionLocal, tenant_session
from ..deps import Principal, get_db, get_principal, require_roles
from ..models import Tenant, User
from ..schemas import LoginIn, MeOut, SignupIn, TokenOut, UserCreateIn
from ..security import DUMMY_HASH, create_token, hash_password, verify_password

router = APIRouter(tags=["auth"])


@router.post("/auth/signup", response_model=TokenOut, status_code=201)
def signup(body: SignupIn):
    """Crée une organisation (tenant) + son premier administrateur."""
    tenant_id, user_id = uuid4(), uuid4()
    try:
        with tenant_session(tenant_id) as db:
            db.add(Tenant(id=tenant_id, name=body.organization.strip()))
            db.flush()
            db.add(User(id=user_id, tenant_id=tenant_id, email=body.email.lower(),
                        password_hash=hash_password(body.password), role="admin"))
            db.flush()
            audit.record(db, tenant_id=tenant_id, user_id=user_id, action="tenant.signup",
                         resource_type="tenant", resource_id=tenant_id)
    except IntegrityError:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    return TokenOut(access_token=create_token(user_id, tenant_id, "admin"))


@router.post("/auth/login", response_model=TokenOut)
def login(body: LoginIn):
    with SessionLocal() as db:
        row = db.execute(text("SELECT * FROM auth_lookup_user(:e)"),
                         {"e": body.email.lower()}).first()
    hashed = row.password_hash if row else DUMMY_HASH
    ok = verify_password(body.password, hashed)  # toujours exécuté (temps constant)
    if not row or not ok:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid credentials")
    with tenant_session(row.tenant_id) as db:
        audit.record(db, tenant_id=row.tenant_id, user_id=row.id, action="user.login",
                     resource_type="user", resource_id=row.id)
    return TokenOut(access_token=create_token(row.id, row.tenant_id, row.role))


@router.get("/me", response_model=MeOut)
def me(p: Principal = Depends(get_principal)):
    return MeOut(user_id=p.user_id, tenant_id=p.tenant_id, role=p.role)


@router.post("/users", status_code=201)
def create_user(body: UserCreateIn, p: Principal = Depends(require_roles("admin")),
                db: Session = Depends(get_db)):
    """Un admin ajoute un collègue dans SA propre organisation."""
    user = User(tenant_id=p.tenant_id, email=body.email.lower(),
                password_hash=hash_password(body.password), role=body.role)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    audit.record(db, tenant_id=p.tenant_id, user_id=p.user_id, action="user.create",
                 resource_type="user", resource_id=user.id)
    return {"id": user.id, "email": user.email, "role": user.role}
