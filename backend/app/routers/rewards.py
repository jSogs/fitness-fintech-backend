"""Rewards and points endpoints."""

from fastapi import APIRouter, Depends, Query
from supabase import Client
from decimal import Decimal
from typing import List

from ..database import get_db, Tables
from ..dependencies import get_current_user, AuthenticatedUser
from ..services.rewards_engine import RewardsEngine, get_rewards_engine
from ..models.schemas import (
    RewardBalanceResponse,
    RewardHistoryItem,
    RewardHistoryResponse,
    WeeklyStatusResponse,
    RewardType,
)

router = APIRouter()


@router.get("/balance", response_model=RewardBalanceResponse)
async def get_reward_balance(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get current reward balances for the user.
    
    Returns:
    - total_points: Current available points
    - lifetime_points: Total points ever earned
    - points_value_usd: Dollar value of current points (1000 pts = $5)
    - total_cashback: Current cashback balance (ledger only, not withdrawable in MVP)
    - lifetime_cashback: Total cashback ever earned
    """
    # Get points balance
    points_result = db.table(Tables.REWARD_BALANCES).select("*").eq("user_id", user.user_id).execute()
    
    total_points = 0
    lifetime_points = 0
    
    if points_result.data:
        total_points = points_result.data[0].get("total_points", 0)
        lifetime_points = points_result.data[0].get("lifetime_points", 0)
    
    # Get cashback balance
    cashback_result = db.table(Tables.CASHBACK_BALANCES).select("*").eq("user_id", user.user_id).execute()
    
    total_cashback = Decimal("0")
    lifetime_cashback = Decimal("0")
    
    if cashback_result.data:
        total_cashback = Decimal(str(cashback_result.data[0].get("total_cashback", 0)))
        lifetime_cashback = Decimal(str(cashback_result.data[0].get("lifetime_cashback", 0)))
    
    # Calculate points value (1000 pts = $5)
    points_value_usd = Decimal(total_points) * Decimal("0.005")
    
    return RewardBalanceResponse(
        total_points=total_points,
        lifetime_points=lifetime_points,
        points_value_usd=points_value_usd,
        total_cashback=total_cashback,
        lifetime_cashback=lifetime_cashback,
    )


@router.get("/history", response_model=RewardHistoryResponse)
async def get_reward_history(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    reward_type: RewardType = Query(None, description="Filter by reward type"),
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get paginated reward earning history.
    
    Shows all rewards earned including:
    - Card spend rewards (gym, apparel, supplements, general)
    - Steps rewards
    - Meal streak rewards
    - Bonus rewards (signup, referral)
    """
    query = db.table(Tables.REWARDS).select("*", count="exact").eq("user_id", user.user_id)
    
    if reward_type:
        query = query.eq("type", reward_type.value)
    
    offset = (page - 1) * page_size
    query = query.order("created_at", desc=True).range(offset, offset + page_size - 1)
    
    result = query.execute()
    
    rewards = []
    for r in result.data:
        rewards.append(RewardHistoryItem(
            id=r["id"],
            type=RewardType(r["type"]),
            points=r["points"],
            description=r.get("description"),
            transaction_id=r.get("transaction_id"),
            created_at=r["created_at"],
        ))
    
    return RewardHistoryResponse(
        rewards=rewards,
        total=result.count or len(rewards),
        page=page,
        page_size=page_size,
    )


@router.get("/weekly-status", response_model=WeeklyStatusResponse)
async def get_weekly_status(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get current week's spending status and rewards eligibility.
    
    Users must spend at least $100 per week to unlock fitness rewards:
    - Bonus points for gym/fitness spend
    - Steps rewards
    - Meal streak rewards
    
    Regular 1x points for general spend are always earned regardless of weekly minimum.
    """
    rewards_engine = get_rewards_engine(db)
    weekly_status = await rewards_engine.get_weekly_spending(user.user_id)
    
    return WeeklyStatusResponse(
        week_start=weekly_status["week_start"],
        week_end=weekly_status["week_end"],
        total_spent=weekly_status["total_spent"],
        minimum_required=weekly_status["minimum_required"],
        rewards_unlocked=weekly_status["rewards_unlocked"],
        amount_to_unlock=weekly_status["amount_to_unlock"],
    )


@router.get("/breakdown")
async def get_rewards_breakdown(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get a breakdown of rewards by category.
    
    Shows how many points were earned from each source:
    - Gym/fitness spend
    - Fitness apparel
    - Supplements
    - General spend
    - Steps
    - Meals
    - Bonuses
    """
    result = db.table(Tables.REWARDS).select("type, points").eq("user_id", user.user_id).execute()
    
    breakdown = {
        "gym_spend": 0,
        "fitness_apparel": 0,
        "supplements": 0,
        "general_spend": 0,
        "steps": 0,
        "meal_streak": 0,
        "signup": 0,
        "referral": 0,
        "photo_bonus": 0,
        "cashback": 0,
    }
    
    for r in result.data:
        reward_type = r.get("type", "general_spend")
        points = r.get("points", 0)
        if points > 0:  # Only count positive (exclude refund adjustments from display)
            breakdown[reward_type] = breakdown.get(reward_type, 0) + points
    
    return {
        "breakdown": breakdown,
        "total_points": sum(breakdown.values()),
        "fitness_related_points": (
            breakdown["gym_spend"] + 
            breakdown["fitness_apparel"] + 
            breakdown["supplements"] + 
            breakdown["steps"] + 
            breakdown["meal_streak"]
        ),
        "spend_points": (
            breakdown["gym_spend"] + 
            breakdown["fitness_apparel"] + 
            breakdown["supplements"] + 
            breakdown["general_spend"]
        ),
    }


@router.get("/leaderboard")
async def get_leaderboard(
    limit: int = Query(10, ge=1, le=50),
    db: Client = Depends(get_db),
):
    """
    Get the top users by lifetime points.
    
    Note: This is a simplified leaderboard. In production, you'd want to:
    - Add privacy controls
    - Use anonymous display names
    - Cache the results
    """
    result = db.table(Tables.REWARD_BALANCES).select(
        "user_id, lifetime_points"
    ).order("lifetime_points", desc=True).limit(limit).execute()
    
    # Get profiles for display names
    leaderboard = []
    for i, entry in enumerate(result.data):
        # Get profile
        profile = db.table(Tables.PROFILES).select("full_name").eq(
            "user_id", entry["user_id"]
        ).single().execute()
        
        name = "Anonymous"
        if profile.data and profile.data.get("full_name"):
            # Show only first name + last initial for privacy
            full_name = profile.data["full_name"]
            parts = full_name.split()
            if len(parts) >= 2:
                name = f"{parts[0]} {parts[1][0]}."
            else:
                name = parts[0] if parts else "Anonymous"
        
        leaderboard.append({
            "rank": i + 1,
            "display_name": name,
            "lifetime_points": entry["lifetime_points"],
        })
    
    return {"leaderboard": leaderboard}
