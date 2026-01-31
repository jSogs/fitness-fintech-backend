"""Steps tracking endpoints for HealthKit/fitness device integration."""

from fastapi import APIRouter, Depends, HTTPException, status, Query
from supabase import Client
from datetime import datetime, timedelta
from datetime import date as date_type
from typing import List, Optional
from pydantic import BaseModel, Field

from ..database import get_db, Tables
from ..dependencies import get_current_user, AuthenticatedUser
from ..services.rewards_engine import RewardsEngine, get_rewards_engine
from ..services.notification_service import get_notification_service


router = APIRouter()


# ============================================
# Request/Response Schemas
# ============================================

class StepsSyncRequest(BaseModel):
    """Request to sync steps from HealthKit or fitness device."""
    steps: int = Field(..., ge=0, description="Total step count for the day")
    date: date_type = Field(..., description="Date of the step count (YYYY-MM-DD)")
    source: str = Field(
        default="apple_health",
        description="Source of step data: apple_health, google_fit, fitbit, garmin, manual"
    )


class StepsBatchSyncRequest(BaseModel):
    """Request to sync multiple days of steps at once."""
    entries: List[StepsSyncRequest] = Field(..., min_length=1, max_length=30)


class StepsLogResponse(BaseModel):
    """Response for a single steps log entry."""
    id: str
    date: date_type
    steps: int
    source: str
    points_awarded: int
    synced_at: datetime


class StepsTodayResponse(BaseModel):
    """Response for today's step data."""
    date: date_type
    steps: int
    points_awarded: int
    points_remaining_today: int
    points_remaining_week: int
    daily_cap: int
    weekly_cap: int
    synced: bool


class StepsWeeklySummaryResponse(BaseModel):
    """Weekly steps summary."""
    week_start: date_type
    week_end: date_type
    total_steps: int
    total_points: int
    daily_breakdown: List[dict]


# ============================================
# Endpoints
# ============================================

@router.post("/sync", response_model=StepsLogResponse)
async def sync_steps(
    request: StepsSyncRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Sync step count from HealthKit or fitness device.
    
    The frontend reads steps from Apple HealthKit (or Google Fit, etc.)
    and sends the daily total to this endpoint.
    
    Points calculation:
    - 1 point per 100 steps
    - Daily cap: 100 points (10,000 steps)
    - Weekly cap: 500 points
    - Requires $100 weekly spend to unlock rewards
    """
    # Validate source
    valid_sources = ["apple_health", "google_fit", "fitbit", "garmin", "manual"]
    if request.source not in valid_sources:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid source. Must be one of: {', '.join(valid_sources)}"
        )
    
    # Don't allow future dates
    if request.date > date_type.today():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot sync steps for future dates"
        )
    
    # Don't allow dates too far in the past (30 days)
    if request.date < date_type.today() - timedelta(days=30):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot sync steps for dates more than 30 days ago"
        )
    
    # Check if entry already exists for this date
    existing = db.table(Tables.STEPS_LOGS).select("*").eq(
        "user_id", user.user_id
    ).eq("date", request.date.isoformat()).execute()
    
    rewards_engine = get_rewards_engine(db)
    
    if existing.data:
        # Update existing entry
        old_record = existing.data[0]
        old_steps = old_record.get("steps", 0)
        old_points = old_record.get("points_awarded", 0)
        
        # Only process if steps increased
        if request.steps > old_steps:
            # Calculate additional points for the new steps
            # We need to recalculate based on total steps
            new_points = await rewards_engine.award_steps_points(
                user_id=user.user_id,
                steps=request.steps,
                log_date=request.date,
            )
            
            # Adjust for already awarded points
            additional_points = max(0, new_points - old_points) if new_points > old_points else 0
            total_points = old_points + additional_points
            
            db.table(Tables.STEPS_LOGS).update({
                "steps": request.steps,
                "source": request.source,
                "points_awarded": total_points,
                "synced_at": datetime.utcnow().isoformat(),
            }).eq("id", old_record["id"]).execute()
            
            updated = db.table(Tables.STEPS_LOGS).select("*").eq(
                "id", old_record["id"]
            ).single().execute()
            record = updated.data
        else:
            record = old_record
    else:
        # Calculate points for new entry
        points_awarded = await rewards_engine.award_steps_points(
            user_id=user.user_id,
            steps=request.steps,
            log_date=request.date,
        )
        
        # Create new entry
        result = db.table(Tables.STEPS_LOGS).insert({
            "user_id": user.user_id,
            "date": request.date.isoformat(),
            "steps": request.steps,
            "source": request.source,
            "points_awarded": points_awarded,
        }).execute()
        record = result.data[0]
        
        # Send notification if points were earned
        if points_awarded > 0:
            try:
                notifier = get_notification_service(db)
                await notifier.steps_reward(user.user_id, request.steps, points_awarded)
            except Exception:
                pass
    
    return StepsLogResponse(
        id=record["id"],
        date=record["date"],
        steps=record["steps"],
        source=record["source"],
        points_awarded=record.get("points_awarded", 0),
        synced_at=record["synced_at"],
    )


@router.post("/sync/batch", response_model=List[StepsLogResponse])
async def sync_steps_batch(
    request: StepsBatchSyncRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Sync multiple days of steps at once.
    
    Useful for initial sync when user first connects HealthKit,
    or for catching up after being offline.
    """
    results = []
    
    for entry in request.entries:
        try:
            # Reuse the single sync logic
            result = await sync_steps(
                request=entry,
                user=user,
                db=db,
            )
            results.append(result)
        except HTTPException:
            # Skip invalid entries but continue with others
            pass
    
    return results


@router.get("/today", response_model=StepsTodayResponse)
async def get_today_steps(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get today's step data and remaining points capacity.
    
    Useful for showing the user how many more steps they can earn points for.
    """
    from ..config import get_settings
    settings = get_settings()
    
    today = date_type.today()
    
    # Get today's entry
    result = db.table(Tables.STEPS_LOGS).select("*").eq(
        "user_id", user.user_id
    ).eq("date", today.isoformat()).execute()
    
    if result.data:
        record = result.data[0]
        steps = record.get("steps", 0)
        points_awarded = record.get("points_awarded", 0)
        synced = True
    else:
        steps = 0
        points_awarded = 0
        synced = False
    
    # Calculate remaining capacity
    daily_cap = settings.daily_steps_points_cap
    points_remaining_today = max(0, daily_cap - points_awarded)
    
    # Get weekly total
    rewards_engine = get_rewards_engine(db)
    week_start, _ = rewards_engine.get_week_boundaries(today)
    
    weekly_logs = db.table(Tables.STEPS_LOGS).select("points_awarded").eq(
        "user_id", user.user_id
    ).gte("date", week_start.isoformat()).execute()
    
    weekly_points = sum(r.get("points_awarded", 0) for r in weekly_logs.data)
    weekly_cap = settings.weekly_steps_points_cap
    points_remaining_week = max(0, weekly_cap - weekly_points)
    
    return StepsTodayResponse(
        date=today,
        steps=steps,
        points_awarded=points_awarded,
        points_remaining_today=min(points_remaining_today, points_remaining_week),
        points_remaining_week=points_remaining_week,
        daily_cap=daily_cap,
        weekly_cap=weekly_cap,
        synced=synced,
    )


@router.get("/history", response_model=List[StepsLogResponse])
async def get_steps_history(
    days: int = Query(default=30, ge=1, le=90, description="Number of days of history"),
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get step history for the past N days.
    """
    start_date = date_type.today() - timedelta(days=days)
    
    result = db.table(Tables.STEPS_LOGS).select("*").eq(
        "user_id", user.user_id
    ).gte("date", start_date.isoformat()).order("date", desc=True).execute()
    
    return [
        StepsLogResponse(
            id=record["id"],
            date=record["date"],
            steps=record["steps"],
            source=record["source"],
            points_awarded=record.get("points_awarded", 0),
            synced_at=record["synced_at"],
        )
        for record in result.data
    ]


@router.get("/weekly", response_model=StepsWeeklySummaryResponse)
async def get_weekly_summary(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get weekly steps summary with daily breakdown.
    """
    rewards_engine = get_rewards_engine(db)
    week_start, week_end = rewards_engine.get_week_boundaries()
    
    # Get all entries for this week
    result = db.table(Tables.STEPS_LOGS).select("*").eq(
        "user_id", user.user_id
    ).gte("date", week_start.isoformat()).lte(
        "date", week_end.isoformat()
    ).order("date", desc=False).execute()
    
    # Build daily breakdown
    daily_breakdown = []
    total_steps = 0
    total_points = 0
    
    # Create a dict for quick lookup
    entries_by_date = {r["date"]: r for r in result.data}
    
    # Fill in all days of the week
    current_date = week_start
    while current_date <= min(week_end, date_type.today()):
        date_str = current_date.isoformat()
        if date_str in entries_by_date:
            entry = entries_by_date[date_str]
            steps = entry.get("steps", 0)
            points = entry.get("points_awarded", 0)
        else:
            steps = 0
            points = 0
        
        daily_breakdown.append({
            "date": date_str,
            "day": current_date.strftime("%A"),
            "steps": steps,
            "points": points,
        })
        
        total_steps += steps
        total_points += points
        current_date += timedelta(days=1)
    
    return StepsWeeklySummaryResponse(
        week_start=week_start,
        week_end=week_end,
        total_steps=total_steps,
        total_points=total_points,
        daily_breakdown=daily_breakdown,
    )
