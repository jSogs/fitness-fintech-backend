"""Sleep tracking endpoints for health app integration."""

from fastapi import APIRouter, Depends, HTTPException, status, Query
from supabase import Client
from datetime import datetime, timedelta
from datetime import date as date_type
from typing import List, Optional
from pydantic import BaseModel, Field

from ..database import get_db, Tables
from ..dependencies import get_current_user, AuthenticatedUser
from ..services.rewards_engine import get_rewards_engine
from ..services.notification_service import get_notification_service
from ..config import get_settings


router = APIRouter()


# ============================================
# Request/Response Schemas
# ============================================

class SleepLogRequest(BaseModel):
    """Request to log sleep data."""
    hours: float = Field(..., ge=0, le=24, description="Hours of sleep")
    date: date_type = Field(..., description="Date of the sleep (night of, YYYY-MM-DD)")
    source: str = Field(
        default="apple_health",
        description="Source of sleep data: apple_health, google_fit, fitbit, garmin, manual"
    )
    bedtime: Optional[str] = Field(None, description="Bedtime (HH:MM format)")
    wake_time: Optional[str] = Field(None, description="Wake time (HH:MM format)")


class SleepBatchLogRequest(BaseModel):
    """Request to log multiple nights of sleep at once."""
    entries: List[SleepLogRequest] = Field(..., min_length=1, max_length=30)


class SleepLogResponse(BaseModel):
    """Response for a single sleep log entry."""
    id: str
    date: date_type
    hours: float
    source: str
    points_awarded: int
    qualifies_for_bonus: bool
    bedtime: Optional[str] = None
    wake_time: Optional[str] = None
    logged_at: datetime


class SleepTodayResponse(BaseModel):
    """Response for last night's sleep data."""
    date: date_type
    hours: float
    points_awarded: int
    qualifies: bool
    minimum_hours: float
    points_per_night: int
    logged: bool


class SleepWeeklySummaryResponse(BaseModel):
    """Weekly sleep summary."""
    week_start: date_type
    week_end: date_type
    total_hours: float
    average_hours: float
    qualifying_nights: int
    nights_for_bonus: int
    total_points: int
    bonus_unlocked: bool
    bonus_points: int
    daily_breakdown: List[dict]


# ============================================
# Endpoints
# ============================================

@router.post("/log", response_model=SleepLogResponse)
async def log_sleep(
    request: SleepLogRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Log sleep data from HealthKit or fitness device.
    
    Points calculation:
    - 7+ hours: 25 points per night (pending)
    - 5+ nights/week of 7+ hours: 150 bonus points (pending)
    - Weekly cap: 325 points
    - Points are PENDING until $100 weekly spend is met
    """
    settings = get_settings()
    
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
            detail="Cannot log sleep for future dates"
        )
    
    # Don't allow dates too far in the past (30 days)
    if request.date < date_type.today() - timedelta(days=30):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot log sleep for dates more than 30 days ago"
        )
    
    # Check if entry already exists for this date
    existing = db.table(Tables.SLEEP_LOGS).select("*").eq(
        "user_id", user.user_id
    ).eq("date", request.date.isoformat()).execute()
    
    rewards_engine = get_rewards_engine(db)
    
    if existing.data:
        # Update existing entry
        old_record = existing.data[0]
        
        # Update the record
        db.table(Tables.SLEEP_LOGS).update({
            "hours": request.hours,
            "source": request.source,
            "bedtime": request.bedtime,
            "wake_time": request.wake_time,
            "logged_at": datetime.utcnow().isoformat(),
        }).eq("id", old_record["id"]).execute()
        
        # If hours changed significantly, we might need to recalculate
        # For simplicity, we keep the original points (no gaming by logging less then more)
        updated = db.table(Tables.SLEEP_LOGS).select("*").eq(
            "id", old_record["id"]
        ).single().execute()
        record = updated.data
        
    else:
        # Calculate points for new entry
        reward_result = await rewards_engine.award_sleep_points(
            user_id=user.user_id,
            hours=request.hours,
            log_date=request.date,
        )
        
        points_awarded = reward_result.get("total_points", 0)
        bonus_awarded = reward_result.get("bonus_awarded", 0)
        
        # Create new entry
        result = db.table(Tables.SLEEP_LOGS).insert({
            "user_id": user.user_id,
            "date": request.date.isoformat(),
            "hours": request.hours,
            "source": request.source,
            "points_awarded": points_awarded,
            "bedtime": request.bedtime,
            "wake_time": request.wake_time,
        }).execute()
        record = result.data[0]
        
        # Send notifications
        if points_awarded > 0:
            try:
                notifier = get_notification_service(db)
                nightly_points = reward_result.get("points_awarded", 0)
                if nightly_points > 0:
                    await notifier.sleep_reward(user.user_id, request.hours, nightly_points)
                if bonus_awarded > 0:
                    await notifier.sleep_consistency_bonus(
                        user.user_id, 
                        reward_result.get("qualifying_nights_this_week", 5),
                        bonus_awarded
                    )
            except Exception:
                pass
    
    return SleepLogResponse(
        id=record["id"],
        date=record["date"],
        hours=record["hours"],
        source=record["source"],
        points_awarded=record.get("points_awarded", 0),
        qualifies_for_bonus=record["hours"] >= settings.sleep_minimum_hours,
        bedtime=record.get("bedtime"),
        wake_time=record.get("wake_time"),
        logged_at=record["logged_at"],
    )


@router.post("/log/batch", response_model=List[SleepLogResponse])
async def log_sleep_batch(
    request: SleepBatchLogRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Log multiple nights of sleep at once.
    
    Useful for initial sync when connecting a new health app.
    """
    responses = []
    
    # Sort entries by date (oldest first) for proper bonus calculation
    sorted_entries = sorted(request.entries, key=lambda x: x.date)
    
    for entry in sorted_entries:
        response = await log_sleep(
            request=entry,
            user=user,
            db=db,
        )
        responses.append(response)
    
    return responses


@router.get("/last-night", response_model=SleepTodayResponse)
async def get_last_night_sleep(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Get last night's sleep data."""
    settings = get_settings()
    yesterday = date_type.today() - timedelta(days=1)
    
    result = db.table(Tables.SLEEP_LOGS).select("*").eq(
        "user_id", user.user_id
    ).eq("date", yesterday.isoformat()).execute()
    
    if result.data:
        record = result.data[0]
        return SleepTodayResponse(
            date=record["date"],
            hours=record["hours"],
            points_awarded=record.get("points_awarded", 0),
            qualifies=record["hours"] >= settings.sleep_minimum_hours,
            minimum_hours=settings.sleep_minimum_hours,
            points_per_night=settings.sleep_points_per_night,
            logged=True,
        )
    else:
        return SleepTodayResponse(
            date=yesterday,
            hours=0,
            points_awarded=0,
            qualifies=False,
            minimum_hours=settings.sleep_minimum_hours,
            points_per_night=settings.sleep_points_per_night,
            logged=False,
        )


@router.get("/weekly", response_model=SleepWeeklySummaryResponse)
async def get_weekly_sleep_summary(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Get weekly sleep summary with bonus status."""
    settings = get_settings()
    rewards_engine = get_rewards_engine(db)
    week_start, week_end = rewards_engine.get_week_boundaries()
    
    # Get all sleep logs for this week
    result = db.table(Tables.SLEEP_LOGS).select("*").eq(
        "user_id", user.user_id
    ).gte("date", week_start.isoformat()).lte(
        "date", week_end.isoformat()
    ).order("date").execute()
    
    daily_breakdown = []
    total_hours = 0.0
    total_points = 0
    qualifying_nights = 0
    
    for record in result.data:
        hours = record.get("hours", 0)
        points = record.get("points_awarded", 0)
        qualifies = hours >= settings.sleep_minimum_hours
        
        total_hours += hours
        total_points += points
        if qualifies:
            qualifying_nights += 1
        
        daily_breakdown.append({
            "date": record["date"],
            "hours": hours,
            "points": points,
            "qualifies": qualifies,
        })
    
    # Fill in missing days
    current_date = week_start
    logged_dates = {r["date"] for r in result.data}
    while current_date <= min(week_end, date_type.today()):
        if current_date.isoformat() not in logged_dates:
            daily_breakdown.append({
                "date": current_date.isoformat(),
                "hours": 0,
                "points": 0,
                "qualifies": False,
                "not_logged": True,
            })
        current_date += timedelta(days=1)
    
    # Sort by date
    daily_breakdown.sort(key=lambda x: x["date"])
    
    nights_logged = len(result.data)
    average_hours = total_hours / nights_logged if nights_logged > 0 else 0
    bonus_unlocked = qualifying_nights >= settings.sleep_consistency_nights
    
    return SleepWeeklySummaryResponse(
        week_start=week_start,
        week_end=week_end,
        total_hours=total_hours,
        average_hours=round(average_hours, 1),
        qualifying_nights=qualifying_nights,
        nights_for_bonus=settings.sleep_consistency_nights,
        total_points=total_points,
        bonus_unlocked=bonus_unlocked,
        bonus_points=settings.sleep_consistency_bonus if bonus_unlocked else 0,
        daily_breakdown=daily_breakdown,
    )


@router.get("/history", response_model=List[SleepLogResponse])
async def get_sleep_history(
    days: int = Query(default=30, ge=1, le=90),
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Get sleep history for the past N days."""
    settings = get_settings()
    start_date = date_type.today() - timedelta(days=days)
    
    result = db.table(Tables.SLEEP_LOGS).select("*").eq(
        "user_id", user.user_id
    ).gte("date", start_date.isoformat()).order("date", desc=True).execute()
    
    return [
        SleepLogResponse(
            id=record["id"],
            date=record["date"],
            hours=record["hours"],
            source=record["source"],
            points_awarded=record.get("points_awarded", 0),
            qualifies_for_bonus=record["hours"] >= settings.sleep_minimum_hours,
            bedtime=record.get("bedtime"),
            wake_time=record.get("wake_time"),
            logged_at=record["logged_at"],
        )
        for record in result.data
    ]


@router.get("/stats")
async def get_sleep_stats(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Get overall sleep statistics."""
    settings = get_settings()
    
    # Get all sleep logs
    result = db.table(Tables.SLEEP_LOGS).select("*").eq(
        "user_id", user.user_id
    ).order("date", desc=True).execute()
    
    if not result.data:
        return {
            "total_nights_logged": 0,
            "total_hours": 0,
            "average_hours": 0,
            "qualifying_nights": 0,
            "total_points_earned": 0,
            "current_streak": 0,
            "best_streak": 0,
        }
    
    total_nights = len(result.data)
    total_hours = sum(r.get("hours", 0) for r in result.data)
    qualifying_nights = sum(1 for r in result.data if r.get("hours", 0) >= settings.sleep_minimum_hours)
    total_points = sum(r.get("points_awarded", 0) for r in result.data)
    
    # Calculate current streak (consecutive nights of 7+ hours)
    current_streak = 0
    best_streak = 0
    temp_streak = 0
    
    # Sort by date descending for streak calculation
    sorted_logs = sorted(result.data, key=lambda x: x["date"], reverse=True)
    
    for i, record in enumerate(sorted_logs):
        if record.get("hours", 0) >= settings.sleep_minimum_hours:
            temp_streak += 1
            if i == 0 or (i > 0 and temp_streak > 0):
                # Check if consecutive day
                current_date = date_type.fromisoformat(record["date"])
                if i == 0:
                    current_streak = 1
                elif i > 0:
                    prev_date = date_type.fromisoformat(sorted_logs[i-1]["date"])
                    if (prev_date - current_date).days == 1:
                        current_streak += 1
                    else:
                        break
        else:
            best_streak = max(best_streak, temp_streak)
            temp_streak = 0
            if i == 0:
                current_streak = 0
    
    best_streak = max(best_streak, temp_streak, current_streak)
    
    return {
        "total_nights_logged": total_nights,
        "total_hours": round(total_hours, 1),
        "average_hours": round(total_hours / total_nights, 1) if total_nights > 0 else 0,
        "qualifying_nights": qualifying_nights,
        "qualifying_percentage": round(qualifying_nights / total_nights * 100, 1) if total_nights > 0 else 0,
        "total_points_earned": total_points,
        "current_streak": current_streak,
        "best_streak": best_streak,
        "minimum_hours": settings.sleep_minimum_hours,
        "points_per_night": settings.sleep_points_per_night,
        "consistency_bonus": settings.sleep_consistency_bonus,
    }
