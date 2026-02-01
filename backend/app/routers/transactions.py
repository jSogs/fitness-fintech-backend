"""Transaction history endpoints."""

from fastapi import APIRouter, Depends, Query, HTTPException, status
from supabase import Client
from typing import Optional, List
from decimal import Decimal
from pydantic import BaseModel, Field

from ..database import get_db, Tables
from ..dependencies import get_current_user, AuthenticatedUser
from ..services.ai_verification import get_ai_verification_service, ReceiptVerificationResult
from ..models.schemas import (
    TransactionResponse,
    TransactionListResponse,
    TransactionStatus,
    TransactionType,
)

router = APIRouter()


@router.get("", response_model=TransactionListResponse)
async def list_transactions(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
    status: Optional[TransactionStatus] = Query(None, description="Filter by status"),
    card_id: Optional[str] = Query(None, description="Filter by card ID"),
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get paginated transaction history for the current user.
    
    Supports filtering by:
    - status: PENDING, SETTLED, DECLINED, VOIDED, REFUND
    - card_id: Filter to a specific card
    
    Transactions are ordered by date, newest first.
    """
    # Build query
    query = db.table(Tables.TRANSACTIONS).select("*", count="exact").eq("user_id", user.user_id)
    
    if status:
        query = query.eq("status", status.value)
    
    if card_id:
        query = query.eq("card_id", card_id)
    
    # Apply pagination
    offset = (page - 1) * page_size
    query = query.order("created_at", desc=True).range(offset, offset + page_size - 1)
    
    result = query.execute()
    
    transactions = []
    for txn in result.data:
        transactions.append(TransactionResponse(
            id=txn["id"],
            amount=Decimal(str(txn["amount"])),
            settled_amount=Decimal(str(txn["settled_amount"])) if txn.get("settled_amount") else None,
            type=TransactionType(txn["type"]),
            status=TransactionStatus(txn["status"]),
            category=txn.get("category"),
            mcc=txn.get("mcc"),
            merchant_name=txn.get("merchant_name"),
            description=txn.get("description"),
            receipt_url=txn.get("receipt_url"),
            reward_claimed=txn.get("reward_claimed", False),
            created_at=txn["created_at"],
        ))
    
    return TransactionListResponse(
        transactions=transactions,
        total=result.count or len(transactions),
        page=page,
        page_size=page_size,
    )


@router.get("/summary")
async def get_transaction_summary(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get a summary of the user's transaction activity.
    
    Returns totals for:
    - All time spending
    - This month's spending
    - Transaction counts by status
    """
    from datetime import datetime, timedelta
    
    # Get all settled transactions
    all_txns = db.table(Tables.TRANSACTIONS).select(
        "amount, status, created_at"
    ).eq("user_id", user.user_id).execute()
    
    # Calculate summaries
    total_spent = Decimal("0")
    month_spent = Decimal("0")
    status_counts = {"PENDING": 0, "SETTLED": 0, "DECLINED": 0, "VOIDED": 0, "REFUND": 0}
    
    month_start = datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    
    for txn in all_txns.data:
        status = txn.get("status", "PENDING")
        status_counts[status] = status_counts.get(status, 0) + 1
        
        if status == "SETTLED":
            amount = Decimal(str(txn.get("amount", 0)))
            total_spent += amount
            
            # Check if this month
            created_at = txn.get("created_at", "")
            if created_at:
                try:
                    txn_date = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                    if txn_date >= month_start:
                        month_spent += amount
                except (ValueError, TypeError):
                    pass
    
    return {
        "total_spent_all_time": float(total_spent),
        "total_spent_this_month": float(month_spent),
        "transaction_counts": status_counts,
        "total_transactions": sum(status_counts.values()),
    }


@router.get("/{transaction_id}", response_model=TransactionResponse)
async def get_transaction(
    transaction_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Get details for a specific transaction."""
    result = db.table(Tables.TRANSACTIONS).select("*").eq(
        "id", transaction_id
    ).eq("user_id", user.user_id).single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found"
        )
    
    txn = result.data
    
    return TransactionResponse(
        id=txn["id"],
        amount=Decimal(str(txn["amount"])),
        settled_amount=Decimal(str(txn["settled_amount"])) if txn.get("settled_amount") else None,
        type=TransactionType(txn["type"]),
        status=TransactionStatus(txn["status"]),
        category=txn.get("category"),
        mcc=txn.get("mcc"),
        merchant_name=txn.get("merchant_name"),
        description=txn.get("description"),
        receipt_url=txn.get("receipt_url"),
        reward_claimed=txn.get("reward_claimed", False),
        created_at=txn["created_at"],
    )


# ============================================
# Receipt Upload Endpoints
# ============================================

class ReceiptUploadRequest(BaseModel):
    """Request to upload a receipt for a transaction."""
    receipt_url: str = Field(..., description="URL of the receipt image (from Supabase Storage)")


class ReceiptAnalysisResponse(BaseModel):
    """Response with AI receipt analysis."""
    transaction_id: str
    receipt_url: str
    is_receipt: bool
    merchant_name: Optional[str]
    total_amount: Optional[float]
    date: Optional[str]
    items: List[dict]
    is_fitness_related: bool
    fitness_items: List[str]
    is_healthy_food_store: bool
    healthy_food_items: List[str]
    health_score: int
    bonus_points_awarded: int
    points_breakdown: dict
    message: str


@router.post("/{transaction_id}/receipt", response_model=ReceiptAnalysisResponse)
async def upload_receipt(
    transaction_id: str,
    request: ReceiptUploadRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Upload a receipt photo for a transaction.
    
    The receipt will be analyzed by AI to:
    1. Verify it's a valid receipt
    2. Extract merchant, items, and total
    3. Check if items are fitness-related
    4. Award bonus points for fitness purchases
    
    Bonus points for fitness items on receipts:
    - 2x points for gym/fitness purchases
    - 1.5x points for health food items
    """
    # Verify transaction exists and belongs to user
    result = db.table(Tables.TRANSACTIONS).select("*").eq(
        "id", transaction_id
    ).eq("user_id", user.user_id).single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found"
        )
    
    txn = result.data
    
    # Check if receipt already uploaded
    if txn.get("receipt_url"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Receipt already uploaded for this transaction"
        )
    
    # Analyze receipt with AI
    ai_service = get_ai_verification_service()
    verification = await ai_service.verify_receipt(image_url=request.receipt_url)
    
    # Update transaction with receipt URL
    db.table(Tables.TRANSACTIONS).update({
        "receipt_url": request.receipt_url,
    }).eq("id", transaction_id).execute()
    
    # Calculate bonus points based on receipt analysis
    bonus_points = 0
    points_breakdown = {
        "fitness_items": 0,
        "healthy_food_store": 0,
        "healthy_food_items": 0,
        "health_score_bonus": 0,
    }
    message = "Receipt uploaded successfully."
    
    if verification.is_receipt:
        from ..services.rewards_engine import get_rewards_engine
        rewards_engine = get_rewards_engine(db)
        
        # 1. Fitness items bonus (gym, supplements, etc.)
        if verification.is_fitness_related and verification.fitness_items:
            fitness_points = 50 + (len(verification.fitness_items) * 15)
            points_breakdown["fitness_items"] = min(fitness_points, 150)
        
        # 2. Health food store bonus (Whole Foods, Trader Joe's, etc.)
        if verification.is_healthy_food_store:
            points_breakdown["healthy_food_store"] = 75
        
        # 3. Healthy food items bonus (diet drinks, low-carb, organic, etc.)
        if verification.healthy_food_items:
            healthy_points = len(verification.healthy_food_items) * 10
            points_breakdown["healthy_food_items"] = min(healthy_points, 100)
        
        # 4. Overall health score bonus
        if verification.health_score >= 80:
            points_breakdown["health_score_bonus"] = 50
        elif verification.health_score >= 60:
            points_breakdown["health_score_bonus"] = 25
        
        # Calculate total bonus points
        bonus_points = sum(points_breakdown.values())
        
        # Cap at 300 total bonus points per receipt
        bonus_points = min(bonus_points, 300)
        
        if bonus_points > 0:
            # Determine reward type based on what was detected
            if points_breakdown["fitness_items"] > 0:
                reward_type = "fitness_apparel"
                description_items = verification.fitness_items[:3]
            elif points_breakdown["healthy_food_items"] > 0:
                reward_type = "meal_streak"
                description_items = verification.healthy_food_items[:3]
            else:
                reward_type = "general_spend"
                description_items = [verification.merchant_name or "healthy purchase"]
            
            await rewards_engine._create_reward(
                user_id=user.user_id,
                transaction_id=transaction_id,
                points=bonus_points,
                reward_type=reward_type,
                description=f"Receipt bonus: {', '.join(description_items)}",
            )
        
        # Build message
        messages = []
        if points_breakdown["fitness_items"] > 0:
            messages.append(f"{points_breakdown['fitness_items']} pts for fitness items")
        if points_breakdown["healthy_food_store"] > 0:
            messages.append(f"{points_breakdown['healthy_food_store']} pts for shopping at {verification.merchant_name}")
        if points_breakdown["healthy_food_items"] > 0:
            messages.append(f"{points_breakdown['healthy_food_items']} pts for {len(verification.healthy_food_items)} healthy items")
        if points_breakdown["health_score_bonus"] > 0:
            messages.append(f"{points_breakdown['health_score_bonus']} pts health bonus")
        
        if messages:
            message = f"Receipt verified! Earned {bonus_points} bonus points: " + ", ".join(messages)
        else:
            message = "Receipt verified. No bonus items detected."
    else:
        message = "Image uploaded but doesn't appear to be a receipt."
    
    return ReceiptAnalysisResponse(
        transaction_id=transaction_id,
        receipt_url=request.receipt_url,
        is_receipt=verification.is_receipt,
        merchant_name=verification.merchant_name,
        total_amount=verification.total_amount,
        date=verification.date,
        items=verification.items,
        is_fitness_related=verification.is_fitness_related,
        fitness_items=verification.fitness_items,
        is_healthy_food_store=verification.is_healthy_food_store,
        healthy_food_items=verification.healthy_food_items,
        health_score=verification.health_score,
        bonus_points_awarded=bonus_points,
        points_breakdown=points_breakdown,
        message=message,
    )
