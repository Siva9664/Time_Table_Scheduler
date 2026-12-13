# pyrefly: ignore [missing-import]
import re
from datetime import datetime

import jwt
from fastapi import Depends, HTTPException, Request, status
# pyrefly: ignore [missing-import]
from pymongo.database import Database

from ..database.database import get_client, get_db
from .config import settings


_DEMO_ADMIN = {
    "_id": "mock_admin_id",
    "username": "admin",
    "is_admin": True,
}
_firebase_jwk_client = None


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _demo_admin() -> dict:
    return {**_DEMO_ADMIN, "tenant_db_name": settings.DB_NAME}


def _verify_firebase_token(token: str) -> dict:
    """Verify a Firebase ID token's signature, audience and issuer.

    Firebase tokens are only accepted when FIREBASE_PROJECT_ID is configured.
    The signing key is fetched from Google's published JWK set.
    """
    global _firebase_jwk_client
    project_id = settings.FIREBASE_PROJECT_ID
    if not project_id:
        raise _unauthorized(
            "Firebase sign-in is not configured on this server (FIREBASE_PROJECT_ID)."
        )
    if _firebase_jwk_client is None:
        _firebase_jwk_client = jwt.PyJWKClient(settings.FIREBASE_JWKS_URL)
    signing_key = _firebase_jwk_client.get_signing_key_from_jwt(token)
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=["RS256"],
        audience=project_id,
        issuer=f"https://securetoken.google.com/{project_id}",
    )


async def get_current_user(request: Request, db: Database = Depends(get_db)) -> dict:
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        # Header-less access is a local-demo convenience only.
        if settings.AUTH_ALLOW_DEMO_TOKENS:
            return _demo_admin()
        raise _unauthorized("Not authenticated")

    token = auth_header.split(" ", 1)[1].strip()

    # 1. Demo tokens (opt-in only)
    if token in ("mock-admin-token-12345", "mock-faculty-token-54321"):
        if not settings.AUTH_ALLOW_DEMO_TOKENS:
            raise _unauthorized("Demo tokens are disabled on this server")
        if token == "mock-admin-token-12345":
            return _demo_admin()
        user = db["users"].find_one({"username": "faculty"})
        if user:
            return user
        return {
            "_id": "mock_faculty_id",
            "username": "faculty",
            "is_admin": False,
            "role": "faculty",
            "tenant_db_name": settings.DB_NAME,
        }

    # 2. Decode the token. The unverified header/claims are only used to route
    #    to the right verifier — never to authenticate.
    try:
        unverified = jwt.decode(token, options={"verify_signature": False})
    except Exception:
        raise _unauthorized("Could not validate credentials")
    iss = str(unverified.get("iss", ""))

    if iss.startswith("https://securetoken.google.com/"):
        try:
            claims = _verify_firebase_token(token)
        except HTTPException:
            raise
        except Exception:
            raise _unauthorized("Could not validate Firebase credentials")
        uid = claims.get("sub")
        email = claims.get("email")

        user = db["users"].find_one({"$or": [{"uid": uid}, {"email": email}]})
        if user:
            if not user.get("uid"):
                db["users"].update_one({"_id": user["_id"]}, {"$set": {"uid": uid}})
                user["uid"] = uid
            return user

        # Auto-onboard verified Firebase users. "Admin" users receive their own
        # isolated tenant database; nobody gains access to another tenant.
        is_admin_user = bool(email and "admin" in email.lower())
        role = "admin" if is_admin_user else "faculty"
        username = email.split("@")[0] if email else f"fb_{uid[:8]}"
        clean_username = re.sub(r"[^a-zA-Z0-9_]", "", username).lower() or "tenant"
        tenant_db_name = (
            f"timetable_db_{clean_username}" if role == "admin" else settings.DB_NAME
        )
        if role == "admin":
            counter = 1
            while db["users"].find_one({"tenant_db_name": tenant_db_name}):
                tenant_db_name = f"timetable_db_{clean_username}_{counter}"
                counter += 1

        new_user = {
            "uid": uid,
            "username": username,
            "email": email,
            "full_name": claims.get("name", username),
            "role": role,
            "is_admin": role == "admin",
            "is_active": True,
            "tenant_db_name": tenant_db_name,
            "created_at": datetime.utcnow(),
        }
        res = db["users"].insert_one(new_user)
        return db["users"].find_one({"_id": res.inserted_id})

    # 3. Backend-issued JWT: the signature MUST verify.
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    except Exception:
        raise _unauthorized("Could not validate credentials")
    username = payload.get("sub")
    if username:
        user = db["users"].find_one({"username": username})
        if user and user.get("is_active", True) is not False:
            return user
    raise _unauthorized("User not found or credentials invalid")


async def get_admin_user(current_user: dict = Depends(get_current_user)) -> dict:
    """Ensures current user is an admin"""
    if not current_user.get("is_admin", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required"
        )
    return current_user


async def get_tenant_db(current_user: dict = Depends(get_current_user)) -> Database:
    """Provides a database connection isolated to the current user's tenant"""
    tenant_db_name = current_user.get("tenant_db_name")
    if not tenant_db_name:
        tenant_db_name = settings.DB_NAME
    client = get_client()
    db = client[tenant_db_name]
    try:
        yield db
    finally:
        pass
