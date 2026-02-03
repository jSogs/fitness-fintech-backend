"""
Notification service for creating and managing user notifications.
"""

from typing import Optional, Dict, Any
from datetime import datetime
from supabase import Client

from ..database import Tables


class NotificationType:
    KYC = "kyc"
    CARD = "card"
    TRANSACTION = "transaction"
    REWARD = "reward"
    REDEMPTION = "redemption"
    FUNDING = "funding"
    MILESTONE = "milestone"
    SYSTEM = "system"


class NotificationService:
    """Service for creating and managing notifications."""
    
    def __init__(self, db: Client):
        self.db = db
    
    async def create(
        self,
        user_id: str,
        type: str,
        title: str,
        message: str,
        data: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Create a new notification."""
        notification_data = {
            "user_id": user_id,
            "type": type,
            "title": title,
            "message": message,
            "data": data or {},
            "read": False,
            "created_at": datetime.utcnow().isoformat(),
        }
        
        try:
            result = self.db.table("notifications").insert(notification_data).execute()
            return result.data[0] if result.data else notification_data
        except Exception as e:
            # Log error but don't fail the main operation
            print(f"Failed to create notification: {e}")
            return notification_data
    
    # ============================================
    # KYC Notifications
    # ============================================
    
    async def kyc_submitted(self, user_id: str) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.KYC,
            title="KYC Submitted",
            message="Your identity verification has been submitted and is being reviewed.",
        )
    
    async def kyc_approved(self, user_id: str) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.KYC,
            title="KYC Approved",
            message="Congratulations! Your identity has been verified. You can now issue your card.",
            data={"action": "issue_card"},
        )
    
    async def kyc_rejected(self, user_id: str, reason: str = None) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.KYC,
            title="KYC Verification Failed",
            message=f"Your identity verification was unsuccessful. {reason or 'Please try again with valid documents.'}",
            data={"action": "resubmit_kyc"},
        )
    
    async def kyc_pending_documents(self, user_id: str) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.KYC,
            title="Additional Documents Required",
            message="Please upload additional documents to complete your verification.",
            data={"action": "upload_documents"},
        )
    
    # ============================================
    # Card Notifications
    # ============================================
    
    async def card_issued(self, user_id: str, card_type: str, last_four: str) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.CARD,
            title="Card Issued",
            message=f"Your {card_type} card ending in {last_four} is now active and ready to use!",
            data={"card_last_four": last_four, "card_type": card_type},
        )
    
    async def card_frozen(self, user_id: str, last_four: str) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.CARD,
            title="Card Frozen",
            message=f"Your card ending in {last_four} has been frozen. No transactions will be allowed.",
            data={"card_last_four": last_four},
        )
    
    async def card_unfrozen(self, user_id: str, last_four: str) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.CARD,
            title="Card Activated",
            message=f"Your card ending in {last_four} has been unfrozen and is ready to use.",
            data={"card_last_four": last_four},
        )
    
    async def card_cancelled(self, user_id: str, last_four: str) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.CARD,
            title="Card Cancelled",
            message=f"Your card ending in {last_four} has been permanently cancelled.",
            data={"card_last_four": last_four},
        )
    
    # ============================================
    # Transaction Notifications
    # ============================================
    
    async def transaction_completed(
        self,
        user_id: str,
        amount: float,
        merchant: str,
        points_earned: int = 0,
    ) -> Dict[str, Any]:
        message = f"Purchase of ${amount:.2f} at {merchant}"
        if points_earned > 0:
            message += f" - You earned {points_earned} points!"
        
        return await self.create(
            user_id=user_id,
            type=NotificationType.TRANSACTION,
            title="Purchase Completed",
            message=message,
            data={"amount": amount, "merchant": merchant, "points_earned": points_earned},
        )
    
    async def transaction_declined(
        self,
        user_id: str,
        amount: float,
        merchant: str,
        reason: str = "Insufficient funds",
    ) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.TRANSACTION,
            title="Transaction Declined",
            message=f"Transaction of ${amount:.2f} at {merchant} was declined. Reason: {reason}",
            data={"amount": amount, "merchant": merchant, "reason": reason},
        )
    
    # ============================================
    # Reward Notifications
    # ============================================
    
    async def reward_earned(
        self,
        user_id: str,
        points: int,
        reason: str,
        reward_type: str = "general",
    ) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.REWARD,
            title="Points Earned!",
            message=f"You earned {points} points for {reason}",
            data={"points": points, "reward_type": reward_type},
        )
    
    async def steps_reward(self, user_id: str, steps: int, points: int) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.REWARD,
            title="Step Bonus!",
            message=f"Great job! {steps:,} steps earned you {points} points today.",
            data={"steps": steps, "points": points, "reward_type": "steps"},
        )
    
    async def meal_reward(self, user_id: str, points: int, health_score: int) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.REWARD,
            title="Healthy Meal Bonus!",
            message=f"Your meal scored {health_score}/100 and earned you {points} points!",
            data={"points": points, "health_score": health_score, "reward_type": "meal"},
        )
    
    async def sleep_reward(self, user_id: str, hours: float, points: int) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.REWARD,
            title="Sleep Bonus!",
            message=f"Great rest! {hours:.1f} hours of sleep earned you {points} pending points.",
            data={"hours": hours, "points": points, "reward_type": "sleep"},
        )
    
    async def sleep_consistency_bonus(self, user_id: str, nights: int, bonus_points: int) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.REWARD,
            title="Sleep Streak Bonus!",
            message=f"Amazing! {nights} nights of quality sleep this week earned you a {bonus_points} point bonus!",
            data={"nights": nights, "bonus_points": bonus_points, "reward_type": "sleep_consistency"},
        )
    
    # ============================================
    # Redemption Notifications
    # ============================================
    
    async def redemption_completed(
        self,
        user_id: str,
        reward_name: str,
        points_spent: int,
    ) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.REDEMPTION,
            title="Reward Redeemed!",
            message=f"You successfully redeemed {reward_name} for {points_spent:,} points.",
            data={"reward_name": reward_name, "points_spent": points_spent},
        )
    
    async def redemption_failed(
        self,
        user_id: str,
        reward_name: str,
        reason: str = "Please try again later.",
    ) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.REDEMPTION,
            title="Redemption Failed",
            message=f"Could not redeem {reward_name}. {reason}",
            data={"reward_name": reward_name},
        )
    
    # ============================================
    # Funding Notifications
    # ============================================
    
    async def funding_initiated(self, user_id: str, amount: float, direction: str) -> Dict[str, Any]:
        action = "deposit" if direction == "DEPOSIT" else "withdrawal"
        return await self.create(
            user_id=user_id,
            type=NotificationType.FUNDING,
            title=f"{action.title()} Initiated",
            message=f"Your ${amount:.2f} {action} is being processed.",
            data={"amount": amount, "direction": direction},
        )
    
    async def funding_completed(self, user_id: str, amount: float, direction: str) -> Dict[str, Any]:
        action = "deposit" if direction == "DEPOSIT" else "withdrawal"
        return await self.create(
            user_id=user_id,
            type=NotificationType.FUNDING,
            title=f"{action.title()} Complete",
            message=f"Your ${amount:.2f} {action} has been completed successfully.",
            data={"amount": amount, "direction": direction},
        )
    
    async def funding_failed(self, user_id: str, amount: float, reason: str = None) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.FUNDING,
            title="Transfer Failed",
            message=f"Your ${amount:.2f} transfer failed. {reason or 'Please try again.'}",
            data={"amount": amount},
        )
    
    # ============================================
    # Milestone Notifications
    # ============================================
    
    async def milestone_reached(self, user_id: str, milestone: str, bonus_points: int = 0) -> Dict[str, Any]:
        message = f"Congratulations! You've reached: {milestone}"
        if bonus_points > 0:
            message += f" Bonus: {bonus_points} points!"
        
        return await self.create(
            user_id=user_id,
            type=NotificationType.MILESTONE,
            title="Milestone Reached!",
            message=message,
            data={"milestone": milestone, "bonus_points": bonus_points},
        )
    
    async def low_balance_warning(self, user_id: str, balance: float) -> Dict[str, Any]:
        return await self.create(
            user_id=user_id,
            type=NotificationType.SYSTEM,
            title="Low Balance Alert",
            message=f"Your card balance is ${balance:.2f}. Consider adding funds.",
            data={"balance": balance, "action": "add_funds"},
        )
    
    # ============================================
    # Pending Points Notifications
    # ============================================
    
    async def pending_points_confirmed(self, user_id: str, points: int) -> Dict[str, Any]:
        """Notify user when pending points are confirmed (hit $100 spend)."""
        return await self.create(
            user_id=user_id,
            type=NotificationType.REWARD,
            title="Points Unlocked!",
            message=f"You hit your $100 weekly goal! {points:,} pending points are now confirmed and ready to spend.",
            data={"points_confirmed": points, "action": "view_rewards"},
        )
    
    async def pending_points_expired(self, user_id: str, points: int) -> Dict[str, Any]:
        """Notify user when pending points expired (didn't hit $100 spend)."""
        return await self.create(
            user_id=user_id,
            type=NotificationType.REWARD,
            title="Points Expired",
            message=f"{points:,} pending points expired because the $100 weekly spend wasn't reached. Keep going this week!",
            data={"points_expired": points},
        )
    
    async def weekly_spend_progress(self, user_id: str, current: float, goal: float, pending_points: int) -> Dict[str, Any]:
        """Notify user of their weekly spend progress (optional, for engagement)."""
        remaining = max(0, goal - current)
        return await self.create(
            user_id=user_id,
            type=NotificationType.REWARD,
            title="Almost There!",
            message=f"You're ${remaining:.2f} away from unlocking {pending_points:,} pending points. Keep spending to hit your $100 goal!",
            data={"current_spend": current, "goal": goal, "remaining": remaining, "pending_points": pending_points},
        )


def get_notification_service(db: Client) -> NotificationService:
    """Factory function to get notification service instance."""
    return NotificationService(db)
