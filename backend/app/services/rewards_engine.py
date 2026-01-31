"""Rewards calculation engine for processing transactions and awarding points/cashback."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional, Dict, Any, Tuple
from supabase import Client

from ..config import get_settings, Settings
from ..database import Tables
from .mcc_classifier import MCCClassifier, get_mcc_classifier, MCCClassification, SpendCategory


class RewardsEngine:
    """
    Engine for calculating and awarding rewards based on card transactions.
    
    Reward Rules:
    1. User must spend at least $100/week to unlock fitness rewards
    2. Gym/fitness spend: 3 points per $1 (only if weekly minimum met)
    3. General spend: 1 point per $1 (always)
    4. Cashback: 3% for fitness apparel, 2% for supplements (ledger only)
    5. Refunds subtract the rewards from the original transaction
    6. Only SETTLED transactions count for rewards
    7. Points: 1000 pts = $5 value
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
    
    async def _calculate_weekly_spend(self, user_id: str, week_start: date, week_end: date) -> Decimal:
        """Calculate total settled spending for a user in a given week."""
        result = self.db.table(Tables.TRANSACTIONS).select(
            "settled_amount, amount"
        ).eq("user_id", user_id).eq("status", "SETTLED").gte(
            "created_at", week_start.isoformat()
        ).lte(
            "created_at", (week_end + timedelta(days=1)).isoformat()
        ).execute()
        
        total = Decimal("0")
        for txn in result.data:
            amount = Decimal(str(txn.get("settled_amount") or txn.get("amount") or 0))
            if amount > 0:  # Only count positive amounts (not refunds)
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
        
        if existing.data:
            record = existing.data[0]
            new_total = Decimal(str(record["total_spent"])) + amount
            rewards_unlocked = new_total >= self.settings.weekly_spend_minimum
            
            self.db.table(Tables.WEEKLY_SPENDING).update({
                "total_spent": float(new_total),
                "rewards_unlocked": rewards_unlocked,
            }).eq("id", record["id"]).execute()
        else:
            rewards_unlocked = amount >= self.settings.weekly_spend_minimum
            self.db.table(Tables.WEEKLY_SPENDING).insert({
                "user_id": user_id,
                "week_start": week_start.isoformat(),
                "week_end": week_end.isoformat(),
                "total_spent": float(amount),
                "rewards_unlocked": rewards_unlocked,
            }).execute()
    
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
        
        Args:
            user_id: User ID
            transaction_id: Our internal transaction ID
            amount: Transaction amount (positive for purchases, negative for refunds)
            mcc: Merchant category code
            merchant_name: Merchant name
            merchant_descriptor: Merchant descriptor
            is_refund: Whether this is a refund transaction
            
        Returns:
            dict with points_earned, cashback_earned, reward_type, classification
        """
        if is_refund or amount < 0:
            return await self._process_refund(user_id, transaction_id, abs(amount))
        
        # Classify the merchant
        classification = self.mcc_classifier.classify(mcc, merchant_name, merchant_descriptor)
        
        # Get weekly status
        weekly_status = await self.get_weekly_spending(user_id)
        weekly_unlocked = weekly_status["rewards_unlocked"]
        
        # Calculate points
        points = 0
        if classification.is_fitness_related and weekly_unlocked:
            # Fitness spend with weekly minimum met: bonus points
            multiplier = self.mcc_classifier.get_points_multiplier(classification)
            points = int(amount * multiplier)
        else:
            # General spend or weekly minimum not met: base points
            points = int(amount * self.settings.points_per_dollar_general)
        
        # Calculate cashback (always tracked, regardless of weekly status)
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
            )
        
        # Update cashback if applicable
        if cashback > 0:
            await self._update_cashback(user_id, cashback)
        
        # Update weekly spending
        await self.update_weekly_spending(user_id, amount)
        
        return {
            "points_earned": points,
            "cashback_earned": float(cashback),
            "reward_type": reward_type,
            "classification": {
                "category": classification.category.value,
                "is_fitness_related": classification.is_fitness_related,
                "weekly_unlocked": weekly_unlocked,
            },
        }
    
    async def _process_refund(self, user_id: str, transaction_id: str, refund_amount: Decimal) -> Dict[str, Any]:
        """
        Process a refund by subtracting rewards from the original transaction.
        """
        # Find the original transaction's rewards
        # Note: In a real system, you'd link refunds to original transactions via Lithic
        # For now, we'll subtract proportionally from recent rewards
        
        # Get user's current balances
        reward_balance = self.db.table(Tables.REWARD_BALANCES).select("*").eq("user_id", user_id).single().execute()
        cashback_balance = self.db.table(Tables.CASHBACK_BALANCES).select("*").eq("user_id", user_id).single().execute()
        
        # Estimate points to subtract (1 point per dollar as conservative estimate)
        points_to_subtract = int(refund_amount)
        
        if reward_balance.data:
            current_points = reward_balance.data.get("total_points", 0)
            new_points = max(0, current_points - points_to_subtract)
            self.db.table(Tables.REWARD_BALANCES).update({
                "total_points": new_points,
            }).eq("user_id", user_id).execute()
        
        # Create a negative reward record for audit trail
        await self._create_reward(
            user_id=user_id,
            transaction_id=transaction_id,
            points=-points_to_subtract,
            reward_type="general_spend",
            description=f"Refund adjustment",
        )
        
        # Update weekly spending (subtract the amount)
        await self.update_weekly_spending(user_id, -refund_amount)
        
        return {
            "points_earned": -points_to_subtract,
            "cashback_earned": 0,
            "reward_type": "refund",
            "classification": {
                "category": "refund",
                "is_fitness_related": False,
                "weekly_unlocked": False,
            },
        }
    
    async def _create_reward(
        self,
        user_id: str,
        transaction_id: Optional[str],
        points: int,
        reward_type: str,
        description: str,
    ):
        """Create a reward record and update the user's balance."""
        # Create reward record
        self.db.table(Tables.REWARDS).insert({
            "user_id": user_id,
            "transaction_id": transaction_id,
            "points": points,
            "type": reward_type,
            "description": description,
        }).execute()
        
        # Update total balance
        if points != 0:
            balance = self.db.table(Tables.REWARD_BALANCES).select("*").eq("user_id", user_id).single().execute()
            
            if balance.data:
                current_total = balance.data.get("total_points", 0)
                current_lifetime = balance.data.get("lifetime_points", 0)
                
                new_total = max(0, current_total + points)
                new_lifetime = current_lifetime + max(0, points)  # Lifetime only increases
                
                self.db.table(Tables.REWARD_BALANCES).update({
                    "total_points": new_total,
                    "lifetime_points": new_lifetime,
                }).eq("user_id", user_id).execute()
            else:
                # Create balance record if doesn't exist
                self.db.table(Tables.REWARD_BALANCES).insert({
                    "user_id": user_id,
                    "total_points": max(0, points),
                    "lifetime_points": max(0, points),
                }).execute()
    
    async def _update_cashback(self, user_id: str, cashback_amount: Decimal):
        """Update user's cashback balance."""
        balance = self.db.table(Tables.CASHBACK_BALANCES).select("*").eq("user_id", user_id).single().execute()
        
        if balance.data:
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
        Award points for a verified healthy meal.
        
        Args:
            user_id: User ID
            meal_log_id: Meal log ID
            streak_day: Current streak day count
            
        Returns:
            Points awarded
        """
        # Check weekly eligibility
        weekly_status = await self.get_weekly_spending(user_id)
        if not weekly_status["rewards_unlocked"]:
            return 0  # No rewards without weekly minimum spend
        
        # Base points for meal
        base_points = self.settings.meal_points_base
        
        # Streak bonus: +10 points per streak day, up to 50 bonus
        streak_bonus = min(streak_day * 10, 50)
        
        total_points = base_points + streak_bonus
        
        await self._create_reward(
            user_id=user_id,
            transaction_id=None,
            points=total_points,
            reward_type="meal_streak",
            description=f"Healthy meal (Day {streak_day} streak)",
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
        Award points for daily steps.
        
        Args:
            user_id: User ID
            steps: Number of steps
            log_date: Date of the steps
            
        Returns:
            Points awarded
        """
        # Check weekly eligibility
        weekly_status = await self.get_weekly_spending(user_id)
        if not weekly_status["rewards_unlocked"]:
            return 0
        
        # Calculate points: 1 point per 100 steps, capped at daily max
        raw_points = steps // 100
        daily_cap = self.settings.daily_steps_points_cap
        daily_points = min(raw_points, daily_cap)
        
        # Check weekly cap
        week_start, _ = self.get_week_boundaries(log_date)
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
            await self._create_reward(
                user_id=user_id,
                transaction_id=None,
                points=final_points,
                reward_type="steps",
                description=f"{steps:,} steps on {log_date.isoformat()}",
            )
        
        return final_points


def get_rewards_engine(db: Client) -> RewardsEngine:
    """Get rewards engine instance."""
    return RewardsEngine(db)
