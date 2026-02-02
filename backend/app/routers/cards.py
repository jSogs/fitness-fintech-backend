"""Card management endpoints for creating and managing debit cards."""

from fastapi import APIRouter, Depends, HTTPException, status
from supabase import Client
from datetime import date, datetime
from typing import List

from ..database import get_db, Tables
from ..dependencies import get_current_user, verify_kyc_approved, AuthenticatedUser
from ..services.lithic_service import LithicService, get_lithic_service
from ..models.schemas import (
    CardCreateRequest,
    CardResponse,
    CardDetailsResponse,
    CardFreezeRequest,
    CardSettingsUpdateRequest,
    CardType,
    CardStatus,
    SpendingLimitPeriod,
    SuccessResponse,
)
from ..services.notification_service import get_notification_service
from decimal import Decimal

router = APIRouter()


@router.post("/create", response_model=CardDetailsResponse)
async def create_card(
    request: CardCreateRequest,
    user: AuthenticatedUser = Depends(verify_kyc_approved),
    db: Client = Depends(get_db),
    lithic: LithicService = Depends(get_lithic_service),
):
    """
    Create a new virtual or physical debit card.
    
    Requirements:
    - User must have approved KYC status
    - Physical cards require a shipping address
    
    The card will be created in Lithic and linked to the user's account.
    Virtual cards are immediately available; physical cards will be shipped.
    """
    # Get user's Lithic account token from KYC record
    kyc_result = db.table(Tables.KYC_STATUS).select("lithic_account_holder_token").eq("user_id", user.user_id).single().execute()
    
    if not kyc_result.data or not kyc_result.data.get("lithic_account_holder_token"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No Lithic account found. Please complete KYC first."
        )
    
    account_holder_token = kyc_result.data["lithic_account_holder_token"]
    
    # Get account token from account holder
    try:
        account_holder = await lithic.get_account_holder(account_holder_token)
        account_token = account_holder.get("account_token")
        
        if not account_token:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Lithic account not fully set up. Please contact support."
            )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to retrieve account: {str(e)}"
        )
    
    # Validate physical card requirements
    if request.card_type == CardType.PHYSICAL:
        if not all([
            request.shipping_address_line1,
            request.shipping_city,
            request.shipping_state,
            request.shipping_postal_code,
        ]):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Physical cards require a complete shipping address."
            )
    
    try:
        # Get user's name for shipping (physical cards)
        shipping_address = None
        if request.card_type == CardType.PHYSICAL:
            profile = db.table(Tables.PROFILES).select("full_name").eq("user_id", user.user_id).single().execute()
            full_name = profile.data.get("full_name", "") if profile.data else ""
            name_parts = full_name.split(" ", 1)
            first_name = name_parts[0] if name_parts else "Cardholder"
            last_name = name_parts[1] if len(name_parts) > 1 else ""
            
            shipping_address = {
                "first_name": first_name,
                "last_name": last_name,
                "address_line1": request.shipping_address_line1,
                "address_line2": request.shipping_address_line2 or "",
                "city": request.shipping_city,
                "state": request.shipping_state,
                "postal_code": request.shipping_postal_code,
                "country": request.shipping_country or "USA",
            }
        
        # Create card in Lithic
        lithic_card = await lithic.create_card(
            account_token=account_token,
            card_type=request.card_type.value.upper(),
            shipping_address=shipping_address,
        )
        
        # Calculate expiry date from Lithic response
        exp_year_raw = lithic_card.get("exp_year", datetime.now().year + 3)
        exp_month_raw = lithic_card.get("exp_month", 12)
        exp_year = int(exp_year_raw) if exp_year_raw is not None else datetime.now().year + 3
        exp_month = int(exp_month_raw) if exp_month_raw is not None else 12
        expiry_date = date(exp_year, exp_month, 1)
        
        # Map Lithic state to our status
        state_mapping = {
            "OPEN": CardStatus.ACTIVE,
            "PAUSED": CardStatus.FROZEN,
            "CLOSED": CardStatus.CANCELLED,
        }
        card_status = state_mapping.get(lithic_card.get("state", "OPEN"), CardStatus.ACTIVE)
        
        # Store card in database
        card_data = {
            "user_id": user.user_id,
            "lithic_card_token": lithic_card.get("token"),
            "lithic_account_token": account_token,
            "card_number": lithic_card.get("pan"),  # Full PAN (handle securely!)
            "last_four": lithic_card.get("last_four"),
            "card_type": request.card_type.value,
            "status": card_status.value,
            "expiry_date": expiry_date.isoformat(),
        }
        
        result = db.table(Tables.CARDS).insert(card_data).execute()
        card_record = result.data[0]
        
        # Send notification
        try:
            notifier = get_notification_service(db)
            await notifier.card_issued(
                user_id=user.user_id,
                card_type=request.card_type.value,
                last_four=lithic_card.get("last_four", "****"),
            )
        except Exception:
            pass
        
        return CardDetailsResponse(
            id=card_record["id"],
            card_type=CardType(card_record["card_type"]),
            status=card_status,
            last_four=lithic_card.get("last_four"),
            expiry_date=expiry_date,
            card_name=card_record.get("card_name"),
            spending_limit=Decimal(str(card_record["spending_limit"])) if card_record.get("spending_limit") else None,
            spending_limit_period=SpendingLimitPeriod(card_record["spending_limit_period"]) if card_record.get("spending_limit_period") else None,
            created_at=card_record["created_at"],
            card_number=lithic_card.get("pan"),
            cvv=lithic_card.get("cvv"),
        )
        
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create card: {str(e)}"
        )


@router.get("", response_model=List[CardResponse])
async def list_cards(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    List all cards for the current user.
    
    Returns basic card information. Use GET /cards/{id} for full details.
    """
    result = db.table(Tables.CARDS).select("*").eq("user_id", user.user_id).order("created_at", desc=True).execute()
    
    cards = []
    for card_record in result.data:
        cards.append(CardResponse(
            id=card_record["id"],
            card_type=CardType(card_record["card_type"]),
            status=CardStatus(card_record["status"]),
            last_four=card_record.get("last_four"),
            expiry_date=card_record.get("expiry_date"),
            card_name=card_record.get("card_name"),
            spending_limit=Decimal(str(card_record["spending_limit"])) if card_record.get("spending_limit") else None,
            spending_limit_period=SpendingLimitPeriod(card_record["spending_limit_period"]) if card_record.get("spending_limit_period") else None,
            created_at=card_record["created_at"],
        ))
    
    return cards


@router.get("/{card_id}", response_model=CardDetailsResponse)
async def get_card_details(
    card_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
    lithic: LithicService = Depends(get_lithic_service),
):
    """
    Get full card details including card number and CVV.
    
    This endpoint returns sensitive card information.
    Only the card owner can access this.
    """
    # Get card from database
    result = db.table(Tables.CARDS).select("*").eq("id", card_id).eq("user_id", user.user_id).single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Card not found"
        )
    
    card_record = result.data
    
    # Get fresh card details from Lithic (in case state changed)
    try:
        lithic_card = await lithic.get_card(card_record["lithic_card_token"])
        
        # Update local status if changed
        state_mapping = {
            "OPEN": CardStatus.ACTIVE,
            "PAUSED": CardStatus.FROZEN,
            "CLOSED": CardStatus.CANCELLED,
        }
        lithic_status = state_mapping.get(lithic_card.get("state", "OPEN"), CardStatus.ACTIVE)
        
        if lithic_status.value != card_record["status"]:
            db.table(Tables.CARDS).update({"status": lithic_status.value}).eq("id", card_id).execute()
            card_record["status"] = lithic_status.value
            
    except Exception:
        # If Lithic call fails, use stored data
        lithic_card = {}
    
    return CardDetailsResponse(
        id=card_record["id"],
        card_type=CardType(card_record["card_type"]),
        status=CardStatus(card_record["status"]),
        last_four=card_record.get("last_four"),
        expiry_date=card_record.get("expiry_date"),
        card_name=card_record.get("card_name"),
        spending_limit=Decimal(str(card_record["spending_limit"])) if card_record.get("spending_limit") else None,
        spending_limit_period=SpendingLimitPeriod(card_record["spending_limit_period"]) if card_record.get("spending_limit_period") else None,
        created_at=card_record["created_at"],
        card_number=card_record.get("card_number"),  # From DB (stored at creation)
        cvv=None,  # CVV only available at creation for security
    )


@router.patch("/{card_id}/freeze", response_model=CardResponse)
async def freeze_unfreeze_card(
    card_id: str,
    request: CardFreezeRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
    lithic: LithicService = Depends(get_lithic_service),
):
    """
    Freeze or unfreeze a card.
    
    - freeze=true: Card will be paused (no transactions allowed)
    - freeze=false: Card will be re-activated
    """
    # Get card from database
    result = db.table(Tables.CARDS).select("*").eq("id", card_id).eq("user_id", user.user_id).single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Card not found"
        )
    
    card_record = result.data
    
    # Can't modify cancelled cards
    if card_record["status"] == CardStatus.CANCELLED.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot modify a cancelled card"
        )
    
    # Determine new state
    new_state = "PAUSED" if request.freeze else "OPEN"
    new_status = CardStatus.FROZEN if request.freeze else CardStatus.ACTIVE
    
    try:
        # Update in Lithic
        await lithic.update_card_state(card_record["lithic_card_token"], new_state)
        
        # Update in database
        db.table(Tables.CARDS).update({"status": new_status.value}).eq("id", card_id).execute()
        
        # Send notification
        try:
            notifier = get_notification_service(db)
            last_four = card_record.get("last_four", "****")
            if request.freeze:
                await notifier.card_frozen(user.user_id, last_four)
            else:
                await notifier.card_unfrozen(user.user_id, last_four)
        except Exception:
            pass
        
        return CardResponse(
            id=card_record["id"],
            card_type=CardType(card_record["card_type"]),
            status=new_status,
            last_four=card_record.get("last_four"),
            expiry_date=card_record.get("expiry_date"),
            card_name=card_record.get("card_name"),
            spending_limit=Decimal(str(card_record["spending_limit"])) if card_record.get("spending_limit") else None,
            spending_limit_period=SpendingLimitPeriod(card_record["spending_limit_period"]) if card_record.get("spending_limit_period") else None,
            created_at=card_record["created_at"],
        )
        
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update card: {str(e)}"
        )


@router.patch("/{card_id}/settings", response_model=CardResponse)
async def update_card_settings(
    card_id: str,
    request: CardSettingsUpdateRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Update card settings like name and spending limit.
    
    - card_name: Custom name for the card (e.g., "Groceries", "Travel")
    - spending_limit: Maximum spend allowed per period
    - spending_limit_period: daily, weekly, or monthly
    """
    # Get card from database
    result = db.table(Tables.CARDS).select("*").eq("id", card_id).eq("user_id", user.user_id).single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Card not found"
        )
    
    card_record = result.data
    
    # Build update data
    update_data = {}
    if request.card_name is not None:
        update_data["card_name"] = request.card_name
    if request.spending_limit is not None:
        update_data["spending_limit"] = float(request.spending_limit)
    if request.spending_limit_period is not None:
        update_data["spending_limit_period"] = request.spending_limit_period.value
    
    if not update_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No settings to update"
        )
    
    # Update in database
    db.table(Tables.CARDS).update(update_data).eq("id", card_id).execute()
    
    # Fetch updated record
    updated = db.table(Tables.CARDS).select("*").eq("id", card_id).single().execute()
    card = updated.data
    
    return CardResponse(
        id=card["id"],
        card_type=CardType(card["card_type"]),
        status=CardStatus(card["status"]),
        last_four=card.get("last_four"),
        expiry_date=card.get("expiry_date"),
        card_name=card.get("card_name"),
        spending_limit=Decimal(str(card["spending_limit"])) if card.get("spending_limit") else None,
        spending_limit_period=SpendingLimitPeriod(card["spending_limit_period"]) if card.get("spending_limit_period") else None,
        created_at=card["created_at"],
    )


@router.get("/{card_id}/spending", response_model=dict)
async def get_card_spending(
    card_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get current spending for the card's limit period.
    
    Returns how much has been spent and how much is remaining
    based on the card's spending limit settings.
    """
    from datetime import timedelta
    
    # Get card from database
    result = db.table(Tables.CARDS).select("*").eq("id", card_id).eq("user_id", user.user_id).single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Card not found"
        )
    
    card = result.data
    spending_limit = Decimal(str(card["spending_limit"])) if card.get("spending_limit") else None
    period = card.get("spending_limit_period", "monthly")
    
    # Calculate period start date
    today = datetime.utcnow().date()
    if period == "daily":
        period_start = today
    elif period == "weekly":
        period_start = today - timedelta(days=today.weekday())  # Monday
    else:  # monthly
        period_start = today.replace(day=1)
    
    # Get transactions for this card in the period
    txn_result = db.table(Tables.TRANSACTIONS).select("amount, type").eq(
        "card_id", card_id
    ).gte("created_at", period_start.isoformat()).execute()
    
    # Sum up debits (spending)
    total_spent = Decimal("0")
    for txn in txn_result.data or []:
        if txn.get("type") == "debit":
            total_spent += Decimal(str(txn["amount"]))
    
    remaining = None
    if spending_limit is not None:
        remaining = max(Decimal("0"), spending_limit - total_spent)
    
    return {
        "card_id": card_id,
        "card_name": card.get("card_name"),
        "spending_limit": float(spending_limit) if spending_limit else None,
        "spending_limit_period": period,
        "period_start": period_start.isoformat(),
        "total_spent": float(total_spent),
        "remaining": float(remaining) if remaining is not None else None,
        "limit_reached": remaining is not None and remaining <= 0,
    }


@router.delete("/{card_id}", response_model=SuccessResponse)
async def cancel_card(
    card_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
    lithic: LithicService = Depends(get_lithic_service),
):
    """
    Permanently cancel a card.
    
    Warning: This action cannot be undone. The card will be closed
    and can no longer be used for transactions.
    """
    # Get card from database
    result = db.table(Tables.CARDS).select("*").eq("id", card_id).eq("user_id", user.user_id).single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Card not found"
        )
    
    card_record = result.data
    
    if card_record["status"] == CardStatus.CANCELLED.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Card is already cancelled"
        )
    
    try:
        # Close in Lithic
        await lithic.update_card_state(card_record["lithic_card_token"], "CLOSED")
        
        # Update in database
        db.table(Tables.CARDS).update({"status": CardStatus.CANCELLED.value}).eq("id", card_id).execute()
        
        # Send notification
        try:
            notifier = get_notification_service(db)
            await notifier.card_cancelled(user.user_id, card_record.get("last_four", "****"))
        except Exception:
            pass
        
        return SuccessResponse(
            success=True,
            message="Card has been permanently cancelled"
        )
        
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to cancel card: {str(e)}"
        )
