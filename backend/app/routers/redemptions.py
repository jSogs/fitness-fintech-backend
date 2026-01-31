"""
Rewards redemption endpoints.

Allows users to browse available rewards and redeem their points.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from supabase import Client
from datetime import datetime
from typing import Optional, List
from decimal import Decimal
from pydantic import BaseModel, Field
from enum import Enum

from ..database import get_db, Tables
from ..dependencies import get_current_user, AuthenticatedUser
from ..services.notification_service import get_notification_service


router = APIRouter()


# ============================================
# Schemas
# ============================================

class RewardCategory(str, Enum):
    CASHBACK = "cashback"
    GIFT_CARD = "gift_card"
    SUBSCRIPTION = "subscription"
    MERCHANDISE = "merchandise"
    DONATION = "donation"


class RedemptionStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RewardCatalogItem(BaseModel):
    """A reward available for redemption."""
    id: str
    name: str
    description: Optional[str]
    category: RewardCategory
    points_cost: int
    dollar_value: Optional[Decimal]
    partner_name: Optional[str]
    image_url: Optional[str]
    featured: bool = False
    in_stock: bool = True  # Based on inventory


class RewardCatalogResponse(BaseModel):
    """Response containing available rewards."""
    rewards: List[RewardCatalogItem]
    total: int
    categories: List[str]


class RedeemRequest(BaseModel):
    """Request to redeem a reward."""
    reward_id: str = Field(..., description="ID of the reward to redeem")


class RedemptionResponse(BaseModel):
    """Response after redeeming a reward."""
    id: str
    reward_name: str
    points_spent: int
    status: RedemptionStatus
    fulfillment_details: Optional[dict]
    redeemed_at: datetime
    message: str


class RedemptionHistoryItem(BaseModel):
    """A past redemption."""
    id: str
    reward_name: str
    reward_category: str
    points_spent: int
    dollar_value: Optional[Decimal]
    status: RedemptionStatus
    fulfillment_details: Optional[dict]
    redeemed_at: datetime
    completed_at: Optional[datetime]


class RedemptionHistoryResponse(BaseModel):
    """User's redemption history."""
    redemptions: List[RedemptionHistoryItem]
    total: int
    total_points_redeemed: int


# ============================================
# Endpoints
# ============================================

@router.get("/catalog", response_model=RewardCatalogResponse)
async def get_reward_catalog(
    category: Optional[RewardCategory] = None,
    featured_only: bool = False,
    db: Client = Depends(get_db),
):
    """
    Get available rewards catalog.
    
    - Filter by category (cashback, gift_card, subscription, etc.)
    - Filter to featured rewards only
    """
    query = db.table("reward_catalog").select("*").eq("is_active", True)
    
    if category:
        query = query.eq("category", category.value)
    
    if featured_only:
        query = query.eq("featured", True)
    
    result = query.order("points_cost").execute()
    
    rewards = []
    for r in result.data or []:
        # Check inventory
        in_stock = r.get("inventory") is None or r.get("inventory", 0) > 0
        
        rewards.append(RewardCatalogItem(
            id=r["id"],
            name=r["name"],
            description=r.get("description"),
            category=r["category"],
            points_cost=r["points_cost"],
            dollar_value=Decimal(str(r["dollar_value"])) if r.get("dollar_value") else None,
            partner_name=r.get("partner_name"),
            image_url=r.get("image_url"),
            featured=r.get("featured", False),
            in_stock=in_stock,
        ))
    
    # Get unique categories
    categories = list(set(r.category.value for r in rewards))
    
    return RewardCatalogResponse(
        rewards=rewards,
        total=len(rewards),
        categories=sorted(categories),
    )


@router.get("/catalog/{reward_id}", response_model=RewardCatalogItem)
async def get_reward_details(
    reward_id: str,
    db: Client = Depends(get_db),
):
    """Get details of a specific reward."""
    result = db.table("reward_catalog").select("*").eq("id", reward_id).eq("is_active", True).single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reward not found"
        )
    
    r = result.data
    in_stock = r.get("inventory") is None or r.get("inventory", 0) > 0
    
    return RewardCatalogItem(
        id=r["id"],
        name=r["name"],
        description=r.get("description"),
        category=r["category"],
        points_cost=r["points_cost"],
        dollar_value=Decimal(str(r["dollar_value"])) if r.get("dollar_value") else None,
        partner_name=r.get("partner_name"),
        image_url=r.get("image_url"),
        featured=r.get("featured", False),
        in_stock=in_stock,
    )


@router.post("/redeem", response_model=RedemptionResponse)
async def redeem_reward(
    request: RedeemRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Redeem points for a reward.
    
    This will:
    1. Verify user has enough points
    2. Verify reward is in stock
    3. Deduct points from user's balance
    4. Create redemption record
    5. For cashback: immediately credit the wallet
    6. For others: mark as pending fulfillment
    """
    # Get the reward
    reward_result = db.table("reward_catalog").select("*").eq("id", request.reward_id).eq("is_active", True).single().execute()
    
    if not reward_result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reward not found or no longer available"
        )
    
    reward = reward_result.data
    
    # Check inventory
    if reward.get("inventory") is not None and reward["inventory"] <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This reward is currently out of stock"
        )
    
    # Get user's points balance
    balance_result = db.table(Tables.REWARD_BALANCES).select("total_points").eq("user_id", user.user_id).single().execute()
    
    if not balance_result.data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No rewards balance found. Earn some points first!"
        )
    
    current_points = balance_result.data["total_points"]
    points_cost = reward["points_cost"]
    
    if current_points < points_cost:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Insufficient points. You have {current_points:,} points but need {points_cost:,} points."
        )
    
    # Process the redemption
    fulfillment_details = None
    redemption_status = RedemptionStatus.PENDING
    message = ""
    
    if reward["category"] == "cashback":
        # Cashback: immediately credit the wallet
        dollar_value = Decimal(str(reward["dollar_value"]))
        
        # Update wallet balance
        wallet_result = db.table(Tables.WALLETS).select("balance").eq("user_id", user.user_id).maybe_single().execute()
        current_balance = Decimal(str(wallet_result.data.get("balance", 0))) if wallet_result.data else Decimal("0")
        new_balance = current_balance + dollar_value
        
        db.table(Tables.WALLETS).upsert({
            "user_id": user.user_id,
            "balance": float(new_balance),
            "currency": "USD",
            "updated_at": datetime.utcnow().isoformat(),
        }, on_conflict="user_id").execute()
        
        fulfillment_details = {
            "type": "statement_credit",
            "amount": float(dollar_value),
            "applied_to_balance": True,
        }
        redemption_status = RedemptionStatus.COMPLETED
        message = f"${dollar_value} has been credited to your card balance!"
        
    elif reward["category"] == "gift_card":
        # Gift card: generate a mock code (in production, integrate with gift card API)
        import secrets
        gift_code = f"GC-{secrets.token_hex(8).upper()}"
        
        fulfillment_details = {
            "type": "digital_gift_card",
            "partner": reward.get("partner_name"),
            "code": gift_code,
            "value": float(reward["dollar_value"]) if reward.get("dollar_value") else None,
            "instructions": f"Use this code at {reward.get('partner_name', 'the partner')} checkout.",
        }
        redemption_status = RedemptionStatus.COMPLETED
        message = f"Your {reward.get('partner_name', '')} gift card code has been generated!"
        
    elif reward["category"] == "subscription":
        # Subscription: generate activation code
        import secrets
        activation_code = f"SUB-{secrets.token_hex(6).upper()}"
        
        fulfillment_details = {
            "type": "subscription_code",
            "partner": reward.get("partner_name"),
            "code": activation_code,
            "instructions": f"Visit {reward.get('partner_name', 'the partner')} and enter this code to activate your subscription.",
        }
        redemption_status = RedemptionStatus.COMPLETED
        message = f"Your {reward.get('partner_name', '')} subscription code is ready!"
        
    elif reward["category"] == "donation":
        # Donation: mark as completed (in production, process actual donation)
        fulfillment_details = {
            "type": "charitable_donation",
            "charity": reward.get("partner_name"),
            "amount": float(reward["dollar_value"]) if reward.get("dollar_value") else None,
            "tax_deductible": True,
        }
        redemption_status = RedemptionStatus.COMPLETED
        message = f"Thank you! ${reward.get('dollar_value', 0)} has been donated to {reward.get('partner_name', 'charity')}."
        
    else:
        # Merchandise or other: pending fulfillment
        fulfillment_details = {
            "type": "pending_shipment",
            "estimated_delivery": "5-7 business days",
        }
        redemption_status = RedemptionStatus.PENDING
        message = "Your order has been placed! You'll receive tracking information soon."
    
    # Deduct points from user's balance
    new_points = current_points - points_cost
    db.table(Tables.REWARD_BALANCES).update({
        "total_points": new_points,
        "updated_at": datetime.utcnow().isoformat(),
    }).eq("user_id", user.user_id).execute()
    
    # Create redemption record
    redemption_data = {
        "user_id": user.user_id,
        "reward_id": reward["id"],
        "points_spent": points_cost,
        "status": redemption_status.value,
        "fulfillment_details": fulfillment_details,
        "redeemed_at": datetime.utcnow().isoformat(),
        "completed_at": datetime.utcnow().isoformat() if redemption_status == RedemptionStatus.COMPLETED else None,
    }
    
    redemption_result = db.table("reward_redemptions").insert(redemption_data).execute()
    redemption_id = redemption_result.data[0]["id"] if redemption_result.data else None
    
    # Update inventory if applicable
    if reward.get("inventory") is not None:
        db.table("reward_catalog").update({
            "inventory": reward["inventory"] - 1,
        }).eq("id", reward["id"]).execute()
    
    # Send notification
    try:
        notifier = get_notification_service(db)
        await notifier.redemption_completed(
            user_id=user.user_id,
            reward_name=reward["name"],
            points_spent=points_cost,
        )
    except Exception:
        pass
    
    return RedemptionResponse(
        id=redemption_id,
        reward_name=reward["name"],
        points_spent=points_cost,
        status=redemption_status,
        fulfillment_details=fulfillment_details,
        redeemed_at=datetime.utcnow(),
        message=message,
    )


@router.get("/history", response_model=RedemptionHistoryResponse)
async def get_redemption_history(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Get user's redemption history."""
    result = db.table("reward_redemptions").select(
        "*, reward_catalog(name, category, dollar_value)"
    ).eq("user_id", user.user_id).order("redeemed_at", desc=True).execute()
    
    redemptions = []
    total_points = 0
    
    for r in result.data or []:
        reward_info = r.get("reward_catalog", {})
        total_points += r["points_spent"]
        
        redemptions.append(RedemptionHistoryItem(
            id=r["id"],
            reward_name=reward_info.get("name", "Unknown Reward"),
            reward_category=reward_info.get("category", "unknown"),
            points_spent=r["points_spent"],
            dollar_value=Decimal(str(reward_info["dollar_value"])) if reward_info.get("dollar_value") else None,
            status=r["status"],
            fulfillment_details=r.get("fulfillment_details"),
            redeemed_at=r["redeemed_at"],
            completed_at=r.get("completed_at"),
        ))
    
    return RedemptionHistoryResponse(
        redemptions=redemptions,
        total=len(redemptions),
        total_points_redeemed=total_points,
    )


@router.get("/history/{redemption_id}", response_model=RedemptionHistoryItem)
async def get_redemption_details(
    redemption_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Get details of a specific redemption."""
    result = db.table("reward_redemptions").select(
        "*, reward_catalog(name, category, dollar_value)"
    ).eq("id", redemption_id).eq("user_id", user.user_id).single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Redemption not found"
        )
    
    r = result.data
    reward_info = r.get("reward_catalog", {})
    
    return RedemptionHistoryItem(
        id=r["id"],
        reward_name=reward_info.get("name", "Unknown Reward"),
        reward_category=reward_info.get("category", "unknown"),
        points_spent=r["points_spent"],
        dollar_value=Decimal(str(reward_info["dollar_value"])) if reward_info.get("dollar_value") else None,
        status=r["status"],
        fulfillment_details=r.get("fulfillment_details"),
        redeemed_at=r["redeemed_at"],
        completed_at=r.get("completed_at"),
    )
