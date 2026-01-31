"""
Notification endpoints for managing user notifications.
"""

from fastapi import APIRouter, Depends, HTTPException, status, Query
from supabase import Client
from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel

from ..database import get_db
from ..dependencies import get_current_user, AuthenticatedUser


router = APIRouter()


# ============================================
# Schemas
# ============================================

class NotificationResponse(BaseModel):
    """A single notification."""
    id: str
    type: str
    title: str
    message: str
    data: Optional[dict] = None
    read: bool
    created_at: datetime


class NotificationListResponse(BaseModel):
    """List of notifications with metadata."""
    notifications: List[NotificationResponse]
    total: int
    unread_count: int


class MarkReadRequest(BaseModel):
    """Request to mark notifications as read."""
    notification_ids: List[str]


class SuccessResponse(BaseModel):
    success: bool
    message: str


# ============================================
# Endpoints
# ============================================

@router.get("", response_model=NotificationListResponse)
async def get_notifications(
    unread_only: bool = Query(False, description="Only return unread notifications"),
    limit: int = Query(50, ge=1, le=100, description="Max notifications to return"),
    offset: int = Query(0, ge=0, description="Offset for pagination"),
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get user's notifications.
    
    - Returns most recent first
    - Filter by unread_only to get only unread
    - Paginate with limit and offset
    """
    try:
        # Build query
        query = db.table("notifications").select("*").eq("user_id", user.user_id)
        
        if unread_only:
            query = query.eq("read", False)
        
        # Get notifications
        result = query.order("created_at", desc=True).range(offset, offset + limit - 1).execute()
        
        notifications = []
        for n in result.data or []:
            notifications.append(NotificationResponse(
                id=n["id"],
                type=n["type"],
                title=n["title"],
                message=n["message"],
                data=n.get("data"),
                read=n["read"],
                created_at=n["created_at"],
            ))
        
        # Get unread count
        unread_result = db.table("notifications").select("id", count="exact").eq(
            "user_id", user.user_id
        ).eq("read", False).execute()
        unread_count = unread_result.count or 0
        
        # Get total count
        total_result = db.table("notifications").select("id", count="exact").eq(
            "user_id", user.user_id
        ).execute()
        total = total_result.count or len(notifications)
        
        return NotificationListResponse(
            notifications=notifications,
            total=total,
            unread_count=unread_count,
        )
        
    except Exception as e:
        # If notifications table doesn't exist, return empty
        return NotificationListResponse(
            notifications=[],
            total=0,
            unread_count=0,
        )


@router.get("/unread-count")
async def get_unread_count(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Get count of unread notifications (for badge display)."""
    try:
        result = db.table("notifications").select("id", count="exact").eq(
            "user_id", user.user_id
        ).eq("read", False).execute()
        
        return {"unread_count": result.count or 0}
    except Exception:
        return {"unread_count": 0}


@router.post("/mark-read", response_model=SuccessResponse)
async def mark_notifications_read(
    request: MarkReadRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Mark specific notifications as read."""
    try:
        db.table("notifications").update({
            "read": True
        }).eq("user_id", user.user_id).in_("id", request.notification_ids).execute()
        
        return SuccessResponse(
            success=True,
            message=f"Marked {len(request.notification_ids)} notifications as read"
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to mark notifications: {str(e)}"
        )


@router.post("/mark-all-read", response_model=SuccessResponse)
async def mark_all_read(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Mark all notifications as read."""
    try:
        db.table("notifications").update({
            "read": True
        }).eq("user_id", user.user_id).eq("read", False).execute()
        
        return SuccessResponse(
            success=True,
            message="All notifications marked as read"
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to mark notifications: {str(e)}"
        )


@router.delete("/{notification_id}", response_model=SuccessResponse)
async def delete_notification(
    notification_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Delete a specific notification."""
    try:
        db.table("notifications").delete().eq(
            "id", notification_id
        ).eq("user_id", user.user_id).execute()
        
        return SuccessResponse(
            success=True,
            message="Notification deleted"
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete notification: {str(e)}"
        )


@router.delete("", response_model=SuccessResponse)
async def clear_all_notifications(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """Delete all notifications for the user."""
    try:
        db.table("notifications").delete().eq("user_id", user.user_id).execute()
        
        return SuccessResponse(
            success=True,
            message="All notifications cleared"
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to clear notifications: {str(e)}"
        )
