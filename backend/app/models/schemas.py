"""Pydantic schemas for API requests and responses."""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Optional, List
from pydantic import BaseModel, Field, EmailStr


# ============================================
# Enums
# ============================================

class CardType(str, Enum):
    VIRTUAL = "virtual"
    PHYSICAL = "physical"


class CardStatus(str, Enum):
    ACTIVE = "active"
    FROZEN = "frozen"
    CANCELLED = "cancelled"


class TransactionStatus(str, Enum):
    PENDING = "PENDING"
    SETTLED = "SETTLED"
    DECLINED = "DECLINED"
    VOIDED = "VOIDED"
    REFUND = "REFUND"


class TransactionType(str, Enum):
    CREDIT = "credit"
    DEBIT = "debit"
    REWARD = "reward"


class KYCStatus(str, Enum):
    NOT_SUBMITTED = "NOT_SUBMITTED"
    PENDING = "PENDING"
    PENDING_DOCUMENT = "PENDING_DOCUMENT"
    PENDING_RESUBMIT = "PENDING_RESUBMIT"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"


class RewardType(str, Enum):
    CASHBACK = "cashback"
    PHOTO_BONUS = "photo_bonus"
    SIGNUP = "signup"
    REFERRAL = "referral"
    GYM_SPEND = "gym_spend"
    STEPS = "steps"
    MEAL_STREAK = "meal_streak"
    FITNESS_APPAREL = "fitness_apparel"
    SUPPLEMENTS = "supplements"
    GENERAL_SPEND = "general_spend"


class MealType(str, Enum):
    BREAKFAST = "breakfast"
    LUNCH = "lunch"
    DINNER = "dinner"
    SNACK = "snack"


# ============================================
# KYC Schemas
# ============================================

class KYCSubmitRequest(BaseModel):
    """Request to submit KYC information."""
    first_name: str = Field(..., min_length=1, max_length=100)
    last_name: str = Field(..., min_length=1, max_length=100)
    email: EmailStr
    phone_number: str = Field(..., min_length=10, max_length=20, description="Phone number (will be cleaned)")
    date_of_birth: date = Field(..., description="Date of birth in YYYY-MM-DD format")
    
    # Address
    address_line1: str = Field(..., min_length=1, max_length=200)
    address_line2: Optional[str] = Field(None, max_length=200)
    city: str = Field(..., min_length=1, max_length=100)
    state: str = Field(..., min_length=2, max_length=50)
    postal_code: str = Field(..., min_length=5, max_length=10)
    country: str = Field(default="USA", min_length=2, max_length=3)
    
    # Government ID
    government_id: str = Field(..., min_length=4, description="SSN last 4 digits or full SSN")

    # Optional document upload URL (stored in Supabase Storage)
    document_url: Optional[str] = Field(None, description="URL of uploaded identity document")
    
    @property
    def cleaned_phone_number(self) -> str:
        """Return phone number with only digits and optional leading +."""
        import re
        # Remove all non-digit characters except leading +
        cleaned = re.sub(r'[^\d+]', '', self.phone_number)
        # Ensure + is only at the start
        if '+' in cleaned:
            cleaned = '+' + cleaned.replace('+', '')
        # Add +1 for US numbers without country code
        if not cleaned.startswith('+') and len(cleaned) == 10:
            cleaned = '+1' + cleaned
        return cleaned


class KYCStatusResponse(BaseModel):
    """Response with KYC verification status."""
    user_id: str
    status: KYCStatus
    status_reasons: Optional[dict] = None
    submitted_at: Optional[datetime] = None
    verified_at: Optional[datetime] = None


# ============================================
# Card Schemas
# ============================================

class CardCreateRequest(BaseModel):
    """Request to create a new card."""
    card_type: CardType = Field(default=CardType.VIRTUAL)
    
    # Only for physical cards
    shipping_address_line1: Optional[str] = None
    shipping_address_line2: Optional[str] = None
    shipping_city: Optional[str] = None
    shipping_state: Optional[str] = None
    shipping_postal_code: Optional[str] = None
    shipping_country: Optional[str] = "USA"


class SpendingLimitPeriod(str, Enum):
    """Spending limit period options."""
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"


class CardResponse(BaseModel):
    """Card information response."""
    id: str
    card_type: CardType
    status: CardStatus
    last_four: Optional[str] = None
    expiry_date: Optional[date] = None
    card_name: Optional[str] = None
    spending_limit: Optional[Decimal] = None
    spending_limit_period: Optional[SpendingLimitPeriod] = None
    created_at: datetime


class CardDetailsResponse(CardResponse):
    """Full card details including sensitive info (only for card owner)."""
    card_number: Optional[str] = None
    cvv: Optional[str] = None


class CardFreezeRequest(BaseModel):
    """Request to freeze/unfreeze a card."""
    freeze: bool = Field(..., description="True to freeze, False to unfreeze")


class CardSettingsUpdateRequest(BaseModel):
    """Request to update card settings."""
    card_name: Optional[str] = Field(None, min_length=1, max_length=50, description="Custom name for the card")
    spending_limit: Optional[Decimal] = Field(None, ge=0, le=100000, description="Spending limit amount")
    spending_limit_period: Optional[SpendingLimitPeriod] = Field(None, description="Period for spending limit")


# ============================================
# Transaction Schemas
# ============================================

class TransactionResponse(BaseModel):
    """Transaction information response."""
    id: str
    amount: Decimal
    settled_amount: Optional[Decimal] = None
    type: TransactionType
    status: TransactionStatus
    category: Optional[str] = None
    mcc: Optional[str] = None
    merchant_name: Optional[str] = None
    description: Optional[str] = None
    receipt_url: Optional[str] = None
    reward_claimed: bool = False
    created_at: datetime


class TransactionListResponse(BaseModel):
    """Paginated list of transactions."""
    transactions: List[TransactionResponse]
    total: int
    page: int
    page_size: int


# ============================================
# Rewards Schemas
# ============================================

class RewardBalanceResponse(BaseModel):
    """Current reward balances."""
    total_points: int = 0
    lifetime_points: int = 0
    points_value_usd: Decimal = Field(default=Decimal("0.00"), description="Points value in USD (1000 pts = $5)")
    total_cashback: Decimal = Decimal("0.00")
    lifetime_cashback: Decimal = Decimal("0.00")


class RewardHistoryItem(BaseModel):
    """Single reward history entry."""
    id: str
    type: RewardType
    points: int
    description: Optional[str] = None
    transaction_id: Optional[str] = None
    created_at: datetime


class RewardHistoryResponse(BaseModel):
    """Paginated reward history."""
    rewards: List[RewardHistoryItem]
    total: int
    page: int
    page_size: int


class WeeklyStatusResponse(BaseModel):
    """Weekly spending and rewards eligibility status."""
    week_start: date
    week_end: date
    total_spent: Decimal
    minimum_required: Decimal
    rewards_unlocked: bool
    amount_to_unlock: Decimal = Field(description="Amount needed to reach minimum (0 if unlocked)")


# ============================================
# Meal Logging Schemas
# ============================================

class MealLogRequest(BaseModel):
    """Request to log a meal with photo."""
    photo_url: str = Field(..., description="URL to the uploaded meal photo")
    meal_type: MealType


class MealLogResponse(BaseModel):
    """Meal log entry response."""
    id: str
    photo_url: str
    meal_type: MealType
    verified: bool
    is_healthy: Optional[bool] = None
    points_awarded: int = 0
    streak_day: int = 0
    logged_at: datetime
    verified_at: Optional[datetime] = None


class MealStreakResponse(BaseModel):
    """Current meal streak information."""
    current_streak: int
    longest_streak: int
    meals_today: int
    points_earned_today: int


# ============================================
# Webhook Schemas
# ============================================

class LithicWebhookPayload(BaseModel):
    """Lithic webhook event payload."""
    token: str
    event_type: str
    payload: dict

    class Config:
        extra = "allow"


# ============================================
# Generic Response Schemas
# ============================================

class SuccessResponse(BaseModel):
    """Generic success response."""
    success: bool = True
    message: str


class ErrorResponse(BaseModel):
    """Generic error response."""
    success: bool = False
    error: str
    detail: Optional[str] = None
