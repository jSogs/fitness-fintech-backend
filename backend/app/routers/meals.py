"""Meal logging endpoints for healthy eating rewards."""

from fastapi import APIRouter, Depends, HTTPException, status, Query
from supabase import Client
from datetime import datetime, date, timedelta
from typing import List, Optional
from pydantic import BaseModel, Field

from ..database import get_db, Tables
from ..dependencies import get_current_user, AuthenticatedUser
from ..services.rewards_engine import RewardsEngine, get_rewards_engine
from ..services.ai_verification import get_ai_verification_service, FoodVerificationResult
from ..services.notification_service import get_notification_service
from ..models.schemas import (
    MealLogRequest,
    MealLogResponse,
    MealStreakResponse,
    MealType,
    SuccessResponse,
)

router = APIRouter()


class MealLogWithAIRequest(BaseModel):
    """Request to log a meal with AI verification."""
    photo_url: str = Field(..., description="URL to the uploaded meal photo (from Supabase Storage)")
    meal_type: MealType
    transaction_id: Optional[str] = Field(None, description="Optional transaction ID to link this meal to")


class MealVerificationResponse(BaseModel):
    """Response with AI verification details."""
    id: str
    photo_url: str
    meal_type: MealType
    verified: bool
    is_healthy: Optional[bool]
    health_score: int
    detected_items: List[str]
    reasoning: str
    points_awarded: int
    streak_day: int
    logged_at: datetime
    transaction_id: Optional[str] = None


@router.post("/log", response_model=MealVerificationResponse)
async def log_meal(
    request: MealLogWithAIRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Log a meal with a photo for AI verification.
    
    The photo will be analyzed by AI to determine if it's healthy food.
    
    Points are only awarded if:
    1. The user has met the $100 weekly spending minimum
    2. The meal is verified as healthy (health_score >= 60)
    
    Streak bonuses:
    - Base: 50 points per meal
    - +10 points per streak day (up to +50 bonus)
    
    You can optionally link a meal to a transaction (e.g., restaurant receipt).
    """
    # Check daily meal limit (max 3 meals per day for rewards)
    today = date.today()
    today_meals = db.table(Tables.MEAL_LOGS).select("id").eq(
        "user_id", user.user_id
    ).gte("logged_at", today.isoformat()).execute()
    
    if len(today_meals.data) >= 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Maximum 3 meal logs per day. You've already logged 3 meals today."
        )
    
    # Verify transaction belongs to user if provided
    if request.transaction_id:
        txn = db.table(Tables.TRANSACTIONS).select("id").eq(
            "id", request.transaction_id
        ).eq("user_id", user.user_id).execute()
        if not txn.data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Transaction not found or doesn't belong to you"
            )
    
    # Use AI to verify the meal photo
    ai_service = get_ai_verification_service()
    verification = await ai_service.verify_food_photo(image_url=request.photo_url)
    
    is_healthy = verification.is_healthy
    verified = verification.is_food  # Only verified if it's actually food
    
    # Calculate current streak
    streak_day = await _calculate_streak(db, user.user_id)
    new_streak = streak_day + 1 if is_healthy else 0
    
    # Create meal log with AI verification results
    meal_data = {
        "user_id": user.user_id,
        "photo_url": request.photo_url,
        "meal_type": request.meal_type.value,
        "verified": verified,
        "is_healthy": is_healthy,
        "streak_day": new_streak,
        "verified_at": datetime.utcnow().isoformat() if verified else None,
        "verification_result": {
            "health_score": verification.health_score,
            "healthiness": verification.healthiness.value,
            "detected_items": verification.detected_items,
            "reasoning": verification.reasoning,
            "confidence": verification.confidence,
        },
    }
    
    result = db.table(Tables.MEAL_LOGS).insert(meal_data).execute()
    meal_record = result.data[0]
    
    # Award points if verified as healthy
    points_awarded = 0
    if verified and is_healthy:
        rewards_engine = get_rewards_engine(db)
        
        # Apply points multiplier based on health score
        base_points = await rewards_engine.award_meal_points(
            user_id=user.user_id,
            meal_log_id=meal_record["id"],
            streak_day=new_streak,
        )
        points_awarded = int(base_points * verification.points_multiplier)
        
        # Update the meal record with final points
        if points_awarded > 0:
            db.table(Tables.MEAL_LOGS).update({
                "points_awarded": points_awarded
            }).eq("id", meal_record["id"]).execute()
            
            # Send notification
            try:
                notifier = get_notification_service(db)
                await notifier.meal_reward(user.user_id, points_awarded, verification.health_score)
            except Exception:
                pass
    
    return MealVerificationResponse(
        id=meal_record["id"],
        photo_url=meal_record["photo_url"],
        meal_type=MealType(meal_record["meal_type"]),
        verified=verified,
        is_healthy=is_healthy,
        health_score=verification.health_score,
        detected_items=verification.detected_items,
        reasoning=verification.reasoning,
        points_awarded=points_awarded,
        streak_day=new_streak,
        logged_at=meal_record["logged_at"],
        transaction_id=request.transaction_id,
    )


@router.get("/history", response_model=List[MealLogResponse])
async def get_meal_history(
    limit: int = Query(20, ge=1, le=100),
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get meal logging history for the current user.
    
    Returns meals ordered by most recent first.
    """
    result = db.table(Tables.MEAL_LOGS).select("*").eq(
        "user_id", user.user_id
    ).order("logged_at", desc=True).limit(limit).execute()
    
    meals = []
    for meal in result.data:
        meals.append(MealLogResponse(
            id=meal["id"],
            photo_url=meal["photo_url"],
            meal_type=MealType(meal["meal_type"]),
            verified=meal.get("verified", False),
            is_healthy=meal.get("is_healthy"),
            points_awarded=meal.get("points_awarded", 0),
            streak_day=meal.get("streak_day", 0),
            logged_at=meal["logged_at"],
            verified_at=meal.get("verified_at"),
        ))
    
    return meals


@router.get("/streak", response_model=MealStreakResponse)
async def get_meal_streak(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get current meal streak information.
    
    A streak is maintained by logging at least one healthy meal per day.
    Missing a day resets the streak to 0.
    """
    current_streak = await _calculate_streak(db, user.user_id)
    
    # Get longest streak
    all_meals = db.table(Tables.MEAL_LOGS).select(
        "streak_day"
    ).eq("user_id", user.user_id).eq("is_healthy", True).execute()
    
    longest_streak = 0
    if all_meals.data:
        longest_streak = max(meal.get("streak_day", 0) for meal in all_meals.data)
    
    # Get today's stats
    today = date.today()
    today_meals = db.table(Tables.MEAL_LOGS).select(
        "points_awarded"
    ).eq("user_id", user.user_id).gte("logged_at", today.isoformat()).execute()
    
    meals_today = len(today_meals.data)
    points_today = sum(meal.get("points_awarded", 0) for meal in today_meals.data)
    
    return MealStreakResponse(
        current_streak=current_streak,
        longest_streak=longest_streak,
        meals_today=meals_today,
        points_earned_today=points_today,
    )


@router.get("/today")
async def get_today_meals(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get today's meal logs.
    
    Useful for showing remaining meal slots (max 3 per day).
    """
    today = date.today()
    
    result = db.table(Tables.MEAL_LOGS).select("*").eq(
        "user_id", user.user_id
    ).gte("logged_at", today.isoformat()).order("logged_at", desc=False).execute()
    
    meals = []
    for meal in result.data:
        meals.append({
            "id": meal["id"],
            "meal_type": meal["meal_type"],
            "is_healthy": meal.get("is_healthy"),
            "points_awarded": meal.get("points_awarded", 0),
            "logged_at": meal["logged_at"],
        })
    
    return {
        "meals": meals,
        "count": len(meals),
        "remaining_slots": max(0, 3 - len(meals)),
        "date": today.isoformat(),
    }


async def _calculate_streak(db: Client, user_id: str) -> int:
    """
    Calculate the current meal streak for a user.
    
    A streak is the number of consecutive days with at least one healthy meal.
    """
    # Get meals from the last 30 days, grouped by day
    thirty_days_ago = date.today() - timedelta(days=30)
    
    result = db.table(Tables.MEAL_LOGS).select(
        "logged_at, is_healthy"
    ).eq("user_id", user_id).eq("is_healthy", True).gte(
        "logged_at", thirty_days_ago.isoformat()
    ).order("logged_at", desc=True).execute()
    
    if not result.data:
        return 0
    
    # Get unique days with healthy meals
    meal_days = set()
    for meal in result.data:
        logged_at = meal.get("logged_at", "")
        if logged_at:
            try:
                meal_date = datetime.fromisoformat(logged_at.replace("Z", "+00:00")).date()
                meal_days.add(meal_date)
            except (ValueError, TypeError):
                pass
    
    if not meal_days:
        return 0
    
    # Count consecutive days from today backwards
    streak = 0
    check_date = date.today()
    
    # Allow for current day to not have a meal yet (streak continues from yesterday)
    if check_date not in meal_days:
        check_date = check_date - timedelta(days=1)
    
    while check_date in meal_days:
        streak += 1
        check_date = check_date - timedelta(days=1)
    
    return streak


# Placeholder for future AI meal verification
async def _verify_meal_with_ai(photo_url: str) -> dict:
    """
    Placeholder for AI-based meal verification.
    
    In production, this would:
    1. Send the photo to an AI service (e.g., GPT-4 Vision, Claude, custom model)
    2. Analyze the meal for healthiness
    3. Return a score and classification
    
    For MVP, we auto-approve all meals.
    """
    # TODO: Implement actual AI verification
    return {
        "is_healthy": True,
        "confidence": 0.95,
        "classification": "healthy_meal",
        "detected_items": ["vegetables", "protein", "grains"],
    }
