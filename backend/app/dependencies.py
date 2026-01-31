"""FastAPI dependencies for authentication and common operations."""

from fastapi import Depends, HTTPException, status, Header
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import jwt, JWTError, jwk
from jose.utils import base64url_decode
from typing import Optional
from supabase import Client
import httpx
import json

from .config import get_settings, Settings
from .database import get_db

# Security scheme for Swagger UI
security = HTTPBearer()

# Cache for JWKS keys
_jwks_cache = {}


class AuthenticatedUser:
    """Represents an authenticated user from Supabase JWT."""
    
    def __init__(self, user_id: str, email: Optional[str] = None, role: str = "authenticated"):
        self.user_id = user_id
        self.email = email
        self.role = role


async def get_jwks(supabase_url: str) -> dict:
    """Fetch JWKS from Supabase for ES256 verification."""
    global _jwks_cache
    
    if supabase_url in _jwks_cache:
        return _jwks_cache[supabase_url]
    
    jwks_url = f"{supabase_url}/auth/v1/.well-known/jwks.json"
    
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(jwks_url)
            if response.status_code == 200:
                _jwks_cache[supabase_url] = response.json()
                return _jwks_cache[supabase_url]
    except Exception as e:
        print(f"[AUTH] Failed to fetch JWKS: {e}")
    
    return {"keys": []}


def get_signing_key(jwks: dict, kid: str) -> Optional[str]:
    """Get the signing key from JWKS by key ID."""
    for key in jwks.get("keys", []):
        if key.get("kid") == kid:
            return jwk.construct(key)
    return None


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    settings: Settings = Depends(get_settings)
) -> AuthenticatedUser:
    """
    Validate Supabase JWT and extract user information.
    
    This middleware verifies the JWT token from the Authorization header
    and returns the authenticated user's information.
    Supports both HS256 (symmetric) and ES256 (asymmetric) algorithms.
    """
    token = credentials.credentials
    
    try:
        # First, decode header to check algorithm
        header = jwt.get_unverified_header(token)
        algorithm = header.get("alg", "HS256")
        kid = header.get("kid")
        
        # Decode without verification to get payload for debugging
        unverified = jwt.get_unverified_claims(token)
        
        if algorithm == "ES256":
            # For ES256, fetch JWKS and verify with public key
            jwks = await get_jwks(settings.supabase_url)
            
            if not kid:
                raise JWTError("No key ID (kid) in token header")
            
            signing_key = get_signing_key(jwks, kid)
            if not signing_key:
                raise JWTError(f"Unable to find signing key for kid: {kid}")
            
            payload = jwt.decode(
                token,
                signing_key,
                algorithms=["ES256"],
                audience="authenticated",
                options={"verify_aud": False}  # Supabase may not always set audience
            )
        else:
            # For HS256, use the JWT secret
            payload = jwt.decode(
                token,
                settings.supabase_jwt_secret,
                algorithms=["HS256"],
                audience="authenticated",
                options={"verify_aud": False}
            )
        
        user_id: str = payload.get("sub")
        email: str = payload.get("email")
        role: str = payload.get("role", "authenticated")
        
        if user_id is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token: missing user ID",
                headers={"WWW-Authenticate": "Bearer"},
            )
        
        return AuthenticatedUser(user_id=user_id, email=email, role=role)
        
    except JWTError as e:
        print(f"[AUTH] JWT Error: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid token: {str(e)}",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def verify_kyc_approved(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db)
) -> AuthenticatedUser:
    """
    Verify that the user has approved KYC status.
    Use this dependency for endpoints that require KYC approval (e.g., card creation).
    """
    result = db.table("kyc_status").select("status").eq("user_id", user.user_id).maybe_single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="KYC verification required. Please submit your identity verification first."
        )
    
    if result.data.get("status") != "ACCEPTED":
        current_status = result.data.get("status", "UNKNOWN")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"KYC verification pending. Current status: {current_status}. Please wait for approval."
        )
    
    return user


async def get_optional_user(
    authorization: Optional[str] = Header(None),
    settings: Settings = Depends(get_settings)
) -> Optional[AuthenticatedUser]:
    """
    Optionally get the current user if a valid token is provided.
    Returns None if no token or invalid token.
    Supports both HS256 and ES256 algorithms.
    """
    if not authorization or not authorization.startswith("Bearer "):
        return None
    
    token = authorization.replace("Bearer ", "")
    
    try:
        # Check algorithm from header
        header = jwt.get_unverified_header(token)
        algorithm = header.get("alg", "HS256")
        kid = header.get("kid")
        
        if algorithm == "ES256":
            # For ES256, fetch JWKS and verify with public key
            jwks = await get_jwks(settings.supabase_url)
            
            if not kid:
                return None
            
            signing_key = get_signing_key(jwks, kid)
            if not signing_key:
                return None
            
            payload = jwt.decode(
                token,
                signing_key,
                algorithms=["ES256"],
                options={"verify_aud": False}
            )
        else:
            # For HS256, use the JWT secret
            payload = jwt.decode(
                token,
                settings.supabase_jwt_secret,
                algorithms=["HS256"],
                options={"verify_aud": False}
            )
        
        user_id = payload.get("sub")
        if user_id:
            return AuthenticatedUser(
                user_id=user_id,
                email=payload.get("email"),
                role=payload.get("role", "authenticated")
            )
    except JWTError:
        pass
    
    return None
