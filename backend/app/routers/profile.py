"""User profile endpoints."""

from fastapi import APIRouter, Depends, HTTPException, status
from supabase import Client
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, Field

from ..database import get_db, Tables
from ..dependencies import get_current_user, AuthenticatedUser


router = APIRouter()


# ============================================
# Schemas
# ============================================

class BillingAddress(BaseModel):
    """Billing address."""
    address_line1: Optional[str] = None
    address_line2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    postal_code: Optional[str] = None
    country: str = "USA"


class ProfileResponse(BaseModel):
    """User profile information."""
    user_id: str
    email: Optional[str] = None
    full_name: Optional[str] = None
    phone: Optional[str] = None
    avatar_url: Optional[str] = None
    billing_address: Optional[BillingAddress] = None
    kyc_status: Optional[str] = None
    onboarding_completed: bool = False
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ProfileUpdateRequest(BaseModel):
    """Request to update profile."""
    full_name: Optional[str] = Field(None, min_length=2, max_length=100)
    phone: Optional[str] = Field(None, min_length=10, max_length=20)
    avatar_url: Optional[str] = None
    onboarding_completed: Optional[bool] = None


class BillingAddressUpdateRequest(BaseModel):
    """Request to update billing address."""
    address_line1: str = Field(..., min_length=1, max_length=200)
    address_line2: Optional[str] = Field(None, max_length=200)
    city: str = Field(..., min_length=1, max_length=100)
    state: str = Field(..., min_length=2, max_length=2)
    postal_code: str = Field(..., min_length=5, max_length=10)
    country: str = Field(default="USA", max_length=3)


# ============================================
# Endpoints
# ============================================

@router.get("", response_model=ProfileResponse)
async def get_profile(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get the current user's profile including billing address.
    """
    # Get profile
    profile = {}
    try:
        profile_result = db.table(Tables.PROFILES).select("*").eq("user_id", user.user_id).maybe_single().execute()
        profile = profile_result.data or {} if profile_result else {}
    except Exception:
        pass
    
    # Get KYC data (for billing address and status)
    kyc = {}
    billing_address = None
    try:
        # First try with address columns
        kyc_result = db.table(Tables.KYC_STATUS).select(
            "status, address_line1, address_line2, city, state, postal_code, country"
        ).eq("user_id", user.user_id).maybe_single().execute()
        kyc = kyc_result.data or {} if kyc_result else {}
        
        # Build billing address if available
        if kyc.get("address_line1"):
            billing_address = BillingAddress(
                address_line1=kyc.get("address_line1"),
                address_line2=kyc.get("address_line2"),
                city=kyc.get("city"),
                state=kyc.get("state"),
                postal_code=kyc.get("postal_code"),
                country=kyc.get("country", "USA"),
            )
    except Exception:
        # If address columns don't exist, just get status
        try:
            kyc_result = db.table(Tables.KYC_STATUS).select("status").eq("user_id", user.user_id).maybe_single().execute()
            kyc = kyc_result.data or {} if kyc_result else {}
        except Exception:
            pass
    
    return ProfileResponse(
        user_id=user.user_id,
        email=user.email,
        full_name=profile.get("full_name"),
        phone=profile.get("phone"),
        avatar_url=profile.get("avatar_url"),
        billing_address=billing_address,
        kyc_status=kyc.get("status"),
        onboarding_completed=profile.get("onboarding_completed", False),
        created_at=profile.get("created_at"),
        updated_at=profile.get("updated_at"),
    )


@router.patch("", response_model=ProfileResponse)
async def update_profile(
    request: ProfileUpdateRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Update the current user's profile.
    """
    update_data = {}
    if request.full_name is not None:
        update_data["full_name"] = request.full_name
    if request.phone is not None:
        update_data["phone"] = request.phone
    if request.avatar_url is not None:
        update_data["avatar_url"] = request.avatar_url
    if request.onboarding_completed is not None:
        update_data["onboarding_completed"] = request.onboarding_completed
    
    if update_data:
        update_data["updated_at"] = datetime.utcnow().isoformat()
        db.table(Tables.PROFILES).update(update_data).eq("user_id", user.user_id).execute()
    
    # Return updated profile
    return await get_profile(user, db)


@router.put("/billing-address", response_model=ProfileResponse)
async def update_billing_address(
    request: BillingAddressUpdateRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Update the user's billing address.
    
    Note: This updates the address in the KYC record. For full KYC changes,
    you may need to contact support depending on your Lithic program's requirements.
    """
    # Check if user has KYC record
    kyc_result = db.table(Tables.KYC_STATUS).select("id").eq("user_id", user.user_id).maybe_single().execute()
    
    if not kyc_result.data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No KYC record found. Please complete KYC verification first."
        )
    
    # Update billing address in KYC record
    update_data = {
        "address_line1": request.address_line1,
        "address_line2": request.address_line2,
        "city": request.city,
        "state": request.state,
        "postal_code": request.postal_code,
        "country": request.country,
    }
    
    db.table(Tables.KYC_STATUS).update(update_data).eq("user_id", user.user_id).execute()
    
    # TODO: In production, you'd also want to update the address in Lithic
    # using lithic.account_holders.update() to keep billing addresses in sync
    
    # Return updated profile
    return await get_profile(user, db)
