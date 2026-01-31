"""KYC (Know Your Customer) endpoints for identity verification."""

from fastapi import APIRouter, Depends, HTTPException, status
from supabase import Client
from datetime import datetime

from ..database import get_db, Tables
from ..dependencies import get_current_user, AuthenticatedUser
from ..services.lithic_service import LithicService, get_lithic_service
from ..services.notification_service import get_notification_service
from ..models.schemas import (
    KYCSubmitRequest,
    KYCStatusResponse,
    KYCStatus,
    SuccessResponse,
)

router = APIRouter()


@router.post("/submit", response_model=KYCStatusResponse)
async def submit_kyc(
    request: KYCSubmitRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
    lithic: LithicService = Depends(get_lithic_service),
):
    """
    Submit KYC information for identity verification.
    
    This endpoint:
    1. Checks if KYC was already submitted
    2. Creates an account holder in Lithic with KYC info
    3. Stores the KYC status in our database
    
    The KYC verification happens asynchronously on Lithic's side.
    Use GET /kyc/status to check the verification result.
    """
    # Check if KYC already exists
    existing = db.table(Tables.KYC_STATUS).select("*").eq("user_id", user.user_id).execute()
    
    if existing.data and len(existing.data) > 0:
        kyc_record = existing.data[0]
        if kyc_record["status"] == "ACCEPTED":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="KYC already verified. No need to resubmit."
            )
        elif kyc_record["status"] in ["PENDING", "PENDING_DOCUMENT"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="KYC verification is already in progress. Please wait for the result."
            )
    
    try:
        # Clean and format phone number
        cleaned_phone = request.cleaned_phone_number
        
        # Submit to Lithic
        result = await lithic.create_account_holder(
            first_name=request.first_name,
            last_name=request.last_name,
            email=request.email,
            phone_number=cleaned_phone,
            date_of_birth=request.date_of_birth,
            address_line1=request.address_line1,
            address_line2=request.address_line2,
            city=request.city,
            state=request.state,
            postal_code=request.postal_code,
            country=request.country,
            government_id=request.government_id,
        )
        
        # Map Lithic status to our status enum
        lithic_status = result.get("status", "PENDING")
        status_mapping = {
            "PENDING": KYCStatus.PENDING,
            "PENDING_DOCUMENT": KYCStatus.PENDING_DOCUMENT,
            "PENDING_RESUBMIT": KYCStatus.PENDING_RESUBMIT,
            "ACCEPTED": KYCStatus.ACCEPTED,
            "REJECTED": KYCStatus.REJECTED,
        }
        mapped_status = status_mapping.get(lithic_status, KYCStatus.PENDING)
        
        # Upsert KYC status in database
        kyc_data = {
            "user_id": user.user_id,
            "lithic_account_holder_token": result.get("token"),
            "status": mapped_status.value,
            "status_reasons": result.get("status_reasons"),
            "submitted_at": datetime.utcnow().isoformat(),
            "verified_at": datetime.utcnow().isoformat() if mapped_status == KYCStatus.ACCEPTED else None,
            # Store billing address
            "address_line1": request.address_line1,
            "address_line2": request.address_line2,
            "city": request.city,
            "state": request.state,
            "postal_code": request.postal_code,
            "country": "USA",
        }
        
        if existing.data and len(existing.data) > 0:
            # Update existing record
            db.table(Tables.KYC_STATUS).update(kyc_data).eq("user_id", user.user_id).execute()
        else:
            # Insert new record
            db.table(Tables.KYC_STATUS).insert(kyc_data).execute()
        
        # If KYC is immediately accepted (sandbox often does this), 
        # also create initial balances and mark onboarding complete
        if mapped_status == KYCStatus.ACCEPTED:
            await _create_initial_balances(db, user.user_id)
            # Mark onboarding as completed
            db.table(Tables.PROFILES).update({
                "onboarding_completed": True,
            }).eq("user_id", user.user_id).execute()
        
        # Update profile with name if not set
        db.table(Tables.PROFILES).update({
            "full_name": f"{request.first_name} {request.last_name}",
            "phone": cleaned_phone,
        }).eq("user_id", user.user_id).execute()
        
        status_reasons = result.get("status_reasons")
        if isinstance(status_reasons, list):
            # Lithic may return an empty list; normalize to dict for schema
            status_reasons = None
        elif status_reasons is not None and not isinstance(status_reasons, dict):
            status_reasons = {"details": status_reasons}

        # Send notification based on status
        try:
            notifier = get_notification_service(db)
            if mapped_status == KYCStatus.ACCEPTED:
                await notifier.kyc_approved(user.user_id)
            elif mapped_status == KYCStatus.REJECTED:
                await notifier.kyc_rejected(user.user_id)
            elif mapped_status == KYCStatus.PENDING_DOCUMENT:
                await notifier.kyc_pending_documents(user.user_id)
            else:
                await notifier.kyc_submitted(user.user_id)
        except Exception:
            pass  # Don't fail KYC submission if notification fails

        return KYCStatusResponse(
            user_id=user.user_id,
            status=mapped_status,
            status_reasons=status_reasons,
            submitted_at=datetime.utcnow(),
            verified_at=datetime.utcnow() if mapped_status == KYCStatus.ACCEPTED else None,
        )
        
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to submit KYC: {str(e)}"
        )


@router.get("/status", response_model=KYCStatusResponse)
async def get_kyc_status(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
    lithic: LithicService = Depends(get_lithic_service),
):
    """
    Get current KYC verification status.
    
    If KYC was submitted, this will also check Lithic for the latest status
    and update our database if there are changes.
    """
    # Get stored KYC status
    result = db.table(Tables.KYC_STATUS).select("*").eq("user_id", user.user_id).execute()
    
    if not result.data or len(result.data) == 0:
        return KYCStatusResponse(
            user_id=user.user_id,
            status=KYCStatus.NOT_SUBMITTED,
            status_reasons=None,
            submitted_at=None,
            verified_at=None,
        )
    
    kyc_record = result.data[0]
    
    # If status is pending, check Lithic for updates
    if kyc_record["status"] in ["PENDING", "PENDING_DOCUMENT", "PENDING_RESUBMIT"]:
        try:
            lithic_result = await lithic.get_account_holder(kyc_record["lithic_account_holder_token"])
            lithic_status = lithic_result.get("status", "PENDING")
            
            # Map and update if changed
            status_mapping = {
                "PENDING": KYCStatus.PENDING,
                "PENDING_DOCUMENT": KYCStatus.PENDING_DOCUMENT,
                "PENDING_RESUBMIT": KYCStatus.PENDING_RESUBMIT,
                "ACCEPTED": KYCStatus.ACCEPTED,
                "REJECTED": KYCStatus.REJECTED,
            }
            mapped_status = status_mapping.get(lithic_status, KYCStatus.PENDING)
            
            if mapped_status.value != kyc_record["status"]:
                status_reasons = lithic_result.get("status_reasons")
                if isinstance(status_reasons, list):
                    status_reasons = None
                elif status_reasons is not None and not isinstance(status_reasons, dict):
                    status_reasons = {"details": status_reasons}

                update_data = {
                    "status": mapped_status.value,
                    "status_reasons": status_reasons,
                }
                
                if mapped_status == KYCStatus.ACCEPTED:
                    update_data["verified_at"] = datetime.utcnow().isoformat()
                    # Create initial balances when accepted
                    await _create_initial_balances(db, user.user_id)
                    # Mark onboarding as completed
                    db.table(Tables.PROFILES).update({
                        "onboarding_completed": True,
                    }).eq("user_id", user.user_id).execute()
                
                db.table(Tables.KYC_STATUS).update(update_data).eq("user_id", user.user_id).execute()
                
                kyc_record["status"] = mapped_status.value
                kyc_record["status_reasons"] = status_reasons
                if mapped_status == KYCStatus.ACCEPTED:
                    kyc_record["verified_at"] = datetime.utcnow().isoformat()
                    
        except Exception:
            # If Lithic call fails, just return stored status
            pass
    
    # Normalize status_reasons: convert list to None, keep dict as-is
    status_reasons = kyc_record.get("status_reasons")
    if isinstance(status_reasons, list):
        status_reasons = None
    elif status_reasons is not None and not isinstance(status_reasons, dict):
        status_reasons = None
    
    return KYCStatusResponse(
        user_id=user.user_id,
        status=KYCStatus(kyc_record["status"]),
        status_reasons=status_reasons,
        submitted_at=kyc_record.get("submitted_at"),
        verified_at=kyc_record.get("verified_at"),
    )


async def _create_initial_balances(db: Client, user_id: str):
    """Create initial reward and cashback balances for a new verified user."""
    # Create reward balance if not exists
    existing_reward = db.table(Tables.REWARD_BALANCES).select("id").eq("user_id", user_id).execute()
    if not existing_reward.data:
        db.table(Tables.REWARD_BALANCES).insert({
            "user_id": user_id,
            "total_points": 0,
            "lifetime_points": 0,
        }).execute()
    
    # Create cashback balance if not exists
    existing_cashback = db.table(Tables.CASHBACK_BALANCES).select("id").eq("user_id", user_id).execute()
    if not existing_cashback.data:
        db.table(Tables.CASHBACK_BALANCES).insert({
            "user_id": user_id,
            "total_cashback": 0,
            "lifetime_cashback": 0,
        }).execute()
