"""Rewards calculation engine for processing transactions and awarding points/cashback."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional, Dict, Any, Tuple, List
from supabase import Client

from ..config import get_settings, Settings
from ..database import Tables
from .mcc_classifier import MCCClassifier, get_mcc_classifier, MCCClassification, SpendCategory
from .notification_service import get_notification_service


class PointsStatus:
    """Status for reward points."""
    PENDING = "pending"
    CONFIRMED = "confirmed"
    EXPIRED = "expired"


class RewardsEngine:
    """
    Engine for calculating and awarding rewards based on card transactions.
    
    NEW Reward Rules (Pending Points System):
    1. General spend: 1 point per $1 (ALWAYS confirmed immediately)
    2. Fitness-related rewards are PENDING until weekly minimum is met:
       - Gym/fitness spend: 3 points per $1 (pending)
       - Steps: 1 point per 100 steps (pending)
       - Healthy meals: 50+ points (pending)
    3. At end of week (Sunday 11:59 PM):
       - If user spent $100+: pending points → confirmed
       - If user spent < $100: pending points → expired
    4. Only confirmed points can be redeemed
    5. Points: 1000 pts = $5 value
    """
    
    def __init__(self, db: Client, settings: Optional[Settings] = None):
        self.db = db
        self.settings = settings or get_settings()
        self.mcc_classifier = get_mcc_classifier()
    
    def get_week_boundaries(self, target_date: date = None) -> Tuple[date, date]:
        """Get the Monday-Sunday boundaries for a given date's week."""
        if target_date is None:
            target_date = date.today()
        
        # Monday = 0, Sunday = 6
        days_since_monday = target_date.weekday()
        week_start = target_date - timedelta(days=days_since_monday)
        week_end = week_start + timedelta(days=6)
        
        return week_start, week_end
    
    async def get_weekly_spending(self, user_id: str, week_start: date = None) -> Dict[str, Any]:
        """
        Get weekly spending summary for a user.
        
        Returns:
            dict with total_spent, minimum_required, rewards_unlocked, amount_to_unlock
        """
        if week_start is None:
            week_start, week_end = self.get_week_boundaries()
        else:
            week_end = week_start + timedelta(days=6)
        
        # Check if we have a cached record
        cached = self.db.table(Tables.WEEKLY_SPENDING).select("*").eq(
            "user_id", user_id
        ).eq("week_start", week_start.isoformat()).execute()
        
        if cached.data:
            record = cached.data[0]
            total_spent = Decimal(str(record["total_spent"]))
        else:
            # Calculate from transactions
            total_spent = await self._calculate_weekly_spend(user_id, week_start, week_end)
        
        minimum = self.settings.weekly_spend_minimum
        rewards_unlocked = total_spent >= minimum
        amount_to_unlock = max(Decimal("0"), minimum - total_spent)
        
        return {
            "week_start": week_start,
            "week_end": week_end,
            "total_spent": total_spent,
            "minimum_required": minimum,
            "rewards_unlocked": rewards_unlocked,
            "amount_to_unlock": amount_to_unlock,
        }
    
    async def get_points_summary(self, user_id: str) -> Dict[str, Any]:
        """
        Get complete points summary including pending points.
        
        Returns detailed breakdown of confirmed, pending, and weekly status.
        """
        week_start, week_end = self.get_week_boundaries()
        weekly_status = await self.get_weekly_spending(user_id)
        
        # Get confirmed points (current balance)
        balance_result = self.db.table(Tables.REWARD_BALANCES).select(
            "total_points, pending_points, lifetime_points"
        ).eq("user_id", user_id).maybe_single().execute()
        
        confirmed_points = 0
        pending_points = 0
        lifetime_points = 0
        
        if balance_result and balance_result.data:
            confirmed_points = balance_result.data.get("total_points", 0)
            pending_points = balance_result.data.get("pending_points", 0)
            lifetime_points = balance_result.data.get("lifetime_points", 0)
        
        # Calculate when pending points expire
        week_end_datetime = datetime.combine(week_end, datetime.max.time())
        
        return {
            "confirmed_points": confirmed_points,
            "pending_points": pending_points,
            "lifetime_points": lifetime_points,
            "weekly_spend": float(weekly_status["total_spent"]),
            "spend_to_unlock": float(weekly_status["amount_to_unlock"]),
            "minimum_required": float(weekly_status["minimum_required"]),
            "threshold_met": weekly_status["rewards_unlocked"],
            "week_start": week_start.isoformat(),
            "week_end": week_end.isoformat(),
            "pending_expires_at": week_end_datetime.isoformat() + "Z",
        }
    
    async def _calculate_weekly_spend(self, user_id: str, week_start: date, week_end: date) -> Decimal:
        """Calculate total settled spending for a user in a given week."""
        result = self.db.table(Tables.TRANSACTIONS).select(
            "settled_amount, amount, type"
        ).eq("user_id", user_id).gte(
            "created_at", week_start.isoformat()
        ).lte(
            "created_at", (week_end + timedelta(days=1)).isoformat()
        ).execute()
        
        total = Decimal("0")
        for txn in result.data:
            # Only count debit transactions (spending)
            if txn.get("type") == "debit":
                amount = Decimal(str(txn.get("settled_amount") or txn.get("amount") or 0))
                if amount > 0:
                    total += amount
        
        return total
    
    async def update_weekly_spending(self, user_id: str, amount: Decimal, transaction_date: date = None):
        """Update the weekly spending record for a user."""
        if transaction_date is None:
            transaction_date = date.today()
        
        week_start, week_end = self.get_week_boundaries(transaction_date)
        
        # Get or create weekly spending record
        existing = self.db.table(Tables.WEEKLY_SPENDING).select("*").eq(
            "user_id", user_id
        ).eq("week_start", week_start.isoformat()).execute()
        
        was_unlocked = False
        now_unlocked = False
        
        if existing.data:
            record = existing.data[0]
            was_unlocked = record.get("rewards_unlocked", False)
            new_total = Decimal(str(record["total_spent"])) + amount
            now_unlocked = new_total >= self.settings.weekly_spend_minimum
            
            self.db.table(Tables.WEEKLY_SPENDING).update({
                "total_spent": float(new_total),
                "rewards_unlocked": now_unlocked,
            }).eq("id", record["id"]).execute()
        else:
            now_unlocked = amount >= self.settings.weekly_spend_minimum
            self.db.table(Tables.WEEKLY_SPENDING).insert({
                "user_id": user_id,
                "week_start": week_start.isoformat(),
                "week_end": week_end.isoformat(),
                "total_spent": float(amount),
                "rewards_unlocked": now_unlocked,
            }).execute()
        
        # If threshold was just crossed, immediately confirm pending points
        if not was_unlocked and now_unlocked:
            await self._confirm_pending_points_for_week(user_id, week_start)
    
    async def _confirm_pending_points_for_week(self, user_id: str, week_start: date):
        """
        Immediately confirm all pending points for a user when they hit the weekly threshold.
        Called when $100 spending is reached.
        """
        # Get all pending rewards for this user and week
        pending_rewards = self.db.table(Tables.REWARDS).select("*").eq(
            "user_id", user_id
        ).eq("status", PointsStatus.PENDING).eq(
            "week_start", week_start.isoformat()
        ).execute()
        
        if not pending_rewards.data:
            return  # No pending points to confirm
        
        pending_points = sum(r["points"] for r in pending_rewards.data)
        
        if pending_points <= 0:
            return
        
        # Update all pending rewards to confirmed
        self.db.table(Tables.REWARDS).update({
            "status": PointsStatus.CONFIRMED,
        }).eq("user_id", user_id).eq("status", PointsStatus.PENDING).eq(
            "week_start", week_start.isoformat()
        ).execute()
        
        # Move pending to confirmed in balance
        balance = self.db.table(Tables.REWARD_BALANCES).select("*").eq("user_id", user_id).maybe_single().execute()
        if balance and balance.data:
            current_total = balance.data.get("total_points", 0)
            current_lifetime = balance.data.get("lifetime_points", 0)
            
            self.db.table(Tables.REWARD_BALANCES).update({
                "total_points": current_total + pending_points,
                "lifetime_points": current_lifetime + pending_points,
                "pending_points": 0,
            }).eq("user_id", user_id).execute()
        
        # Send notification
        try:
            notifier = get_notification_service(self.db)
            await notifier.pending_points_confirmed(user_id, pending_points)
        except Exception:
            pass  # Don't fail the main operation if notification fails
    
    async def process_transaction(
        self,
        user_id: str,
        transaction_id: str,
        amount: Decimal,
        mcc: str,
        merchant_name: Optional[str] = None,
        merchant_descriptor: Optional[str] = None,
        is_refund: bool = False,
    ) -> Dict[str, Any]:
        """
        Process a settled transaction and calculate rewards.
        
        - General spend: Points confirmed immediately
        - Fitness spend: Points are PENDING until weekly minimum met
        """
        if is_refund or amount < 0:
            return await self._process_refund(user_id, transaction_id, abs(amount))
        
        # Classify the merchant
        classification = self.mcc_classifier.classify(mcc, merchant_name, merchant_descriptor)
        
        week_start, _ = self.get_week_boundaries()
        
        # Calculate points
        points = 0
        status = PointsStatus.CONFIRMED  # Default for general spend
        
        if classification.is_fitness_related:
            # Fitness spend: bonus points but PENDING
            multiplier = self.mcc_classifier.get_points_multiplier(classification)
            points = int(amount * multiplier)
            status = PointsStatus.PENDING
        else:
            # General spend: base points, immediately confirmed
            points = int(amount * self.settings.points_per_dollar_general)
            status = PointsStatus.CONFIRMED
        
        # Calculate cashback (always tracked immediately)
        cashback = Decimal("0")
        if classification.cashback_eligible:
            cashback = amount * Decimal(str(classification.cashback_rate))
        
        # Get reward type
        reward_type = self.mcc_classifier.get_reward_type(classification)
        
        # Create reward record
        if points > 0:
            await self._create_reward(
                user_id=user_id,
                transaction_id=transaction_id,
                points=points,
                reward_type=reward_type,
                description=f"{'Fitness' if classification.is_fitness_related else 'General'} spend at {merchant_name or 'merchant'}",
                status=status,
                week_start=week_start,
            )
        
        # Update cashback if applicable
        if cashback > 0:
            await self._update_cashback(user_id, cashback)
        
        # Update weekly spending
        await self.update_weekly_spending(user_id, amount)
        
        return {
            "points_earned": points,
            "points_status": status,
            "cashback_earned": float(cashback),
            "reward_type": reward_type,
            "classification": {
                "category": classification.category.value,
                "is_fitness_related": classification.is_fitness_related,
            },
        }
    
    async def _process_refund(self, user_id: str, transaction_id: str, refund_amount: Decimal) -> Dict[str, Any]:
        """Process a refund by subtracting rewards from the original transaction."""
        # Get user's current balances
        reward_balance = self.db.table(Tables.REWARD_BALANCES).select("*").eq("user_id", user_id).maybe_single().execute()
        
        # Estimate points to subtract (1 point per dollar as conservative estimate)
        points_to_subtract = int(refund_amount)
        
        if reward_balance and reward_balance.data:
            current_points = reward_balance.data.get("total_points", 0)
            new_points = max(0, current_points - points_to_subtract)
            self.db.table(Tables.REWARD_BALANCES).update({
                "total_points": new_points,
            }).eq("user_id", user_id).execute()
        
        week_start, _ = self.get_week_boundaries()
        
        # Create a negative reward record for audit trail
        await self._create_reward(
            user_id=user_id,
            transaction_id=transaction_id,
            points=-points_to_subtract,
            reward_type="refund",
            description=f"Refund adjustment",
            status=PointsStatus.CONFIRMED,
            week_start=week_start,
        )
        
        # Update weekly spending (subtract the amount)
        await self.update_weekly_spending(user_id, -refund_amount)
        
        return {
            "points_earned": -points_to_subtract,
            "points_status": PointsStatus.CONFIRMED,
            "cashback_earned": 0,
            "reward_type": "refund",
            "classification": {
                "category": "refund",
                "is_fitness_related": False,
            },
        }
    
    async def _create_reward(
        self,
        user_id: str,
        transaction_id: Optional[str],
        points: int,
        reward_type: str,
        description: str,
        status: str = PointsStatus.CONFIRMED,
        week_start: date = None,
    ):
        """Create a reward record and update the user's balance."""
        if week_start is None:
            week_start, _ = self.get_week_boundaries()
        
        # Create reward record with status
        self.db.table(Tables.REWARDS).insert({
            "user_id": user_id,
            "transaction_id": transaction_id,
            "points": points,
            "type": reward_type,
            "description": description,
            "status": status,
            "week_start": week_start.isoformat(),
        }).execute()
        
        # Update balance based on status
        if points != 0:
            await self._update_balance(user_id, points, status)
    
    async def _update_balance(self, user_id: str, points: int, status: str):
        """Update user's points balance based on status."""
        balance = self.db.table(Tables.REWARD_BALANCES).select("*").eq("user_id", user_id).maybe_single().execute()
        
        if balance and balance.data:
            current_total = balance.data.get("total_points", 0)
            current_pending = balance.data.get("pending_points", 0)
            current_lifetime = balance.data.get("lifetime_points", 0)
            
            if status == PointsStatus.CONFIRMED:
                new_total = max(0, current_total + points)
                new_lifetime = current_lifetime + max(0, points)
                self.db.table(Tables.REWARD_BALANCES).update({
                    "total_points": new_total,
                    "lifetime_points": new_lifetime,
                }).eq("user_id", user_id).execute()
            elif status == PointsStatus.PENDING:
                new_pending = max(0, current_pending + points)
                self.db.table(Tables.REWARD_BALANCES).update({
                    "pending_points": new_pending,
                }).eq("user_id", user_id).execute()
        else:
            # Create balance record if doesn't exist
            if status == PointsStatus.CONFIRMED:
                self.db.table(Tables.REWARD_BALANCES).insert({
                    "user_id": user_id,
                    "total_points": max(0, points),
                    "pending_points": 0,
                    "lifetime_points": max(0, points),
                }).execute()
            elif status == PointsStatus.PENDING:
                self.db.table(Tables.REWARD_BALANCES).insert({
                    "user_id": user_id,
                    "total_points": 0,
                    "pending_points": max(0, points),
                    "lifetime_points": 0,
                }).execute()
    
    async def _update_cashback(self, user_id: str, cashback_amount: Decimal):
        """Update user's cashback balance."""
        balance = self.db.table(Tables.CASHBACK_BALANCES).select("*").eq("user_id", user_id).maybe_single().execute()
        
        if balance and balance.data:
            current_total = Decimal(str(balance.data.get("total_cashback", 0)))
            current_lifetime = Decimal(str(balance.data.get("lifetime_cashback", 0)))
            
            self.db.table(Tables.CASHBACK_BALANCES).update({
                "total_cashback": float(current_total + cashback_amount),
                "lifetime_cashback": float(current_lifetime + cashback_amount),
            }).eq("user_id", user_id).execute()
        else:
            self.db.table(Tables.CASHBACK_BALANCES).insert({
                "user_id": user_id,
                "total_cashback": float(cashback_amount),
                "lifetime_cashback": float(cashback_amount),
            }).execute()
    
    async def award_meal_points(
        self,
        user_id: str,
        meal_log_id: str,
        streak_day: int,
    ) -> int:
        """
        Award PENDING points for a verified healthy meal.
        Points will be confirmed at end of week if spending threshold met.
        """
        week_start, _ = self.get_week_boundaries()
        
        # Base points for meal
        base_points = self.settings.meal_points_base
        
        # Streak bonus: +10 points per streak day, up to 50 bonus
        streak_bonus = min(streak_day * 10, 50)
        
        total_points = base_points + streak_bonus
        
        # Create PENDING reward
        await self._create_reward(
            user_id=user_id,
            transaction_id=None,
            points=total_points,
            reward_type="meal_streak",
            description=f"Healthy meal (Day {streak_day} streak)",
            status=PointsStatus.PENDING,
            week_start=week_start,
        )
        
        # Update meal log with points
        self.db.table(Tables.MEAL_LOGS).update({
            "points_awarded": total_points,
            "streak_day": streak_day,
        }).eq("id", meal_log_id).execute()
        
        return total_points
    
    async def award_steps_points(
        self,
        user_id: str,
        steps: int,
        log_date: date,
    ) -> int:
        """
        Award PENDING points for daily steps.
        Points will be confirmed at end of week if spending threshold met.
        """
        week_start, _ = self.get_week_boundaries(log_date)
        
        # Calculate points: 1 point per 100 steps, capped at daily max
        raw_points = steps // 100
        daily_cap = self.settings.daily_steps_points_cap
        daily_points = min(raw_points, daily_cap)
        
        # Check weekly cap for pending points
        weekly_steps_points = self.db.table(Tables.STEPS_LOGS).select(
            "points_awarded"
        ).eq("user_id", user_id).gte(
            "date", week_start.isoformat()
        ).execute()
        
        weekly_total = sum(r.get("points_awarded", 0) for r in weekly_steps_points.data)
        weekly_cap = self.settings.weekly_steps_points_cap
        remaining_weekly = max(0, weekly_cap - weekly_total)
        
        final_points = min(daily_points, remaining_weekly)
        
        if final_points > 0:
            # Create PENDING reward
            await self._create_reward(
                user_id=user_id,
                transaction_id=None,
                points=final_points,
                reward_type="steps",
                description=f"{steps:,} steps on {log_date.isoformat()}",
                status=PointsStatus.PENDING,
                week_start=week_start,
            )
        
        return final_points
    
    async def award_sleep_points(
        self,
        user_id: str,
        hours: float,
        log_date: date,
    ) -> Dict[str, Any]:
        """
        Award PENDING points for sleep.
        
        Rules:
        - 7+ hours: 25 points per night (pending)
        - 5+ nights/week of 7+ hours: 150 bonus points (pending)
        - Weekly cap: 325 points (7*25 + 150)
        
        Points will be confirmed at end of week if spending threshold met.
        
        Returns dict with points_awarded, bonus_awarded, total_nights_this_week
        """
        week_start, _ = self.get_week_boundaries(log_date)
        
        points_awarded = 0
        bonus_awarded = 0
        
        # Check if 7+ hours
        min_hours = self.settings.sleep_minimum_hours
        if hours < min_hours:
            return {
                "points_awarded": 0,
                "bonus_awarded": 0,
                "qualifies": False,
                "hours_logged": hours,
                "minimum_required": min_hours,
            }
        
        # Get current week's sleep logs to check cap and consistency
        weekly_sleep = self.db.table("sleep_logs").select(
            "hours, points_awarded, date"
        ).eq("user_id", user_id).gte(
            "date", week_start.isoformat()
        ).execute()
        
        # Calculate current weekly points (excluding today if already logged)
        current_weekly_points = sum(
            r.get("points_awarded", 0) 
            for r in weekly_sleep.data 
            if r.get("date") != log_date.isoformat()
        )
        
        # Count qualifying nights this week (7+ hours, excluding today)
        qualifying_nights = sum(
            1 for r in weekly_sleep.data 
            if r.get("hours", 0) >= min_hours and r.get("date") != log_date.isoformat()
        )
        
        # Check weekly cap
        weekly_cap = self.settings.sleep_weekly_cap
        remaining_cap = max(0, weekly_cap - current_weekly_points)
        
        if remaining_cap <= 0:
            return {
                "points_awarded": 0,
                "bonus_awarded": 0,
                "qualifies": True,
                "hours_logged": hours,
                "weekly_cap_reached": True,
            }
        
        # Award nightly points
        nightly_points = self.settings.sleep_points_per_night
        points_awarded = min(nightly_points, remaining_cap)
        
        if points_awarded > 0:
            await self._create_reward(
                user_id=user_id,
                transaction_id=None,
                points=points_awarded,
                reward_type="sleep",
                description=f"{hours:.1f} hours sleep on {log_date.isoformat()}",
                status=PointsStatus.PENDING,
                week_start=week_start,
            )
        
        # Check for consistency bonus (5+ nights of 7+ hours)
        # This night counts toward the total
        total_qualifying_nights = qualifying_nights + 1
        consistency_threshold = self.settings.sleep_consistency_nights
        
        # Check if we just hit the threshold (to avoid awarding bonus multiple times)
        if total_qualifying_nights == consistency_threshold:
            bonus_points = self.settings.sleep_consistency_bonus
            remaining_after_nightly = remaining_cap - points_awarded
            bonus_awarded = min(bonus_points, remaining_after_nightly)
            
            if bonus_awarded > 0:
                await self._create_reward(
                    user_id=user_id,
                    transaction_id=None,
                    points=bonus_awarded,
                    reward_type="sleep_consistency",
                    description=f"Sleep consistency bonus: {consistency_threshold}+ nights of {min_hours}+ hours",
                    status=PointsStatus.PENDING,
                    week_start=week_start,
                )
        
        return {
            "points_awarded": points_awarded,
            "bonus_awarded": bonus_awarded,
            "total_points": points_awarded + bonus_awarded,
            "qualifies": True,
            "hours_logged": hours,
            "qualifying_nights_this_week": total_qualifying_nights,
            "nights_for_bonus": consistency_threshold,
            "bonus_unlocked": total_qualifying_nights >= consistency_threshold,
        }
    
    async def process_weekly_pending_points(self, week_start: date = None) -> Dict[str, Any]:
        """
        Process all pending points for a given week.
        Called by the scheduled edge function on Sunday night.
        
        For each user:
        - If they met $100 threshold: pending → confirmed
        - If they didn't: pending → expired
        
        Returns summary of processing.
        """
        if week_start is None:
            # Default to the week that just ended (last Sunday)
            today = date.today()
            # If today is Monday, process last week. Otherwise process current week.
            if today.weekday() == 0:  # Monday
                week_start = today - timedelta(days=7)
            else:
                week_start, _ = self.get_week_boundaries(today - timedelta(days=1))
        
        week_end = week_start + timedelta(days=6)
        
        # Get all users with pending rewards for this week
        pending_rewards = self.db.table(Tables.REWARDS).select(
            "user_id"
        ).eq("status", PointsStatus.PENDING).eq(
            "week_start", week_start.isoformat()
        ).execute()
        
        # Get unique user IDs
        user_ids = list(set(r["user_id"] for r in pending_rewards.data or []))
        
        results = {
            "week_start": week_start.isoformat(),
            "week_end": week_end.isoformat(),
            "users_processed": 0,
            "total_confirmed": 0,
            "total_expired": 0,
            "details": [],
        }
        
        for user_id in user_ids:
            user_result = await self._process_user_pending_points(user_id, week_start)
            results["users_processed"] += 1
            results["total_confirmed"] += user_result["confirmed"]
            results["total_expired"] += user_result["expired"]
            results["details"].append(user_result)
        
        return results
    
    async def _process_user_pending_points(self, user_id: str, week_start: date) -> Dict[str, Any]:
        """Process pending points for a single user."""
        week_end = week_start + timedelta(days=6)
        
        # Get weekly spending
        weekly_status = await self.get_weekly_spending(user_id, week_start)
        threshold_met = weekly_status["rewards_unlocked"]
        total_spent = weekly_status["total_spent"]
        
        # Get all pending rewards for this user and week
        pending_rewards = self.db.table(Tables.REWARDS).select("*").eq(
            "user_id", user_id
        ).eq("status", PointsStatus.PENDING).eq(
            "week_start", week_start.isoformat()
        ).execute()
        
        pending_points = sum(r["points"] for r in pending_rewards.data or [])
        confirmed_points = 0
        expired_points = 0
        
        if threshold_met:
            # Confirm all pending points
            new_status = PointsStatus.CONFIRMED
            confirmed_points = pending_points
            
            # Update rewards status
            self.db.table(Tables.REWARDS).update({
                "status": PointsStatus.CONFIRMED,
            }).eq("user_id", user_id).eq("status", PointsStatus.PENDING).eq(
                "week_start", week_start.isoformat()
            ).execute()
            
            # Move pending to confirmed in balance
            balance = self.db.table(Tables.REWARD_BALANCES).select("*").eq("user_id", user_id).maybe_single().execute()
            if balance and balance.data:
                current_total = balance.data.get("total_points", 0)
                current_lifetime = balance.data.get("lifetime_points", 0)
                
                self.db.table(Tables.REWARD_BALANCES).update({
                    "total_points": current_total + pending_points,
                    "lifetime_points": current_lifetime + pending_points,
                    "pending_points": 0,
                }).eq("user_id", user_id).execute()
        else:
            # Expire all pending points
            new_status = PointsStatus.EXPIRED
            expired_points = pending_points
            
            # Update rewards status
            self.db.table(Tables.REWARDS).update({
                "status": PointsStatus.EXPIRED,
            }).eq("user_id", user_id).eq("status", PointsStatus.PENDING).eq(
                "week_start", week_start.isoformat()
            ).execute()
            
            # Clear pending points from balance
            self.db.table(Tables.REWARD_BALANCES).update({
                "pending_points": 0,
            }).eq("user_id", user_id).execute()
        
        # Record processing history
        self.db.table("weekly_points_processing").upsert({
            "user_id": user_id,
            "week_start": week_start.isoformat(),
            "week_end": week_end.isoformat(),
            "total_spent": float(total_spent),
            "minimum_required": float(self.settings.weekly_spend_minimum),
            "threshold_met": threshold_met,
            "pending_points_processed": pending_points,
            "confirmed_points": confirmed_points,
            "expired_points": expired_points,
            "processed_at": datetime.utcnow().isoformat(),
        }, on_conflict="user_id,week_start").execute()
        
        # Send notifications
        if pending_points > 0:
            try:
                notifier = get_notification_service(self.db)
                if threshold_met:
                    await notifier.pending_points_confirmed(user_id, confirmed_points)
                else:
                    await notifier.pending_points_expired(user_id, expired_points)
            except Exception:
                pass  # Don't fail if notification fails
        
        return {
            "user_id": user_id,
            "total_spent": float(total_spent),
            "threshold_met": threshold_met,
            "pending": pending_points,
            "confirmed": confirmed_points,
            "expired": expired_points,
        }


def get_rewards_engine(db: Client) -> RewardsEngine:
    """Get rewards engine instance."""
    return RewardsEngine(db)
