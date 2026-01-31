"""
Sandbox simulation endpoints for testing.

These endpoints are ONLY available in sandbox/development mode.
They allow simulating card transactions, funding, and other events
to test the full flow without real money.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from supabase import Client
from datetime import datetime
from typing import Optional, List
from decimal import Decimal
from pydantic import BaseModel, Field
from enum import Enum

from ..database import get_db, Tables
from ..dependencies import get_current_user, verify_kyc_approved, AuthenticatedUser
from ..services.lithic_service import LithicService
from ..config import get_settings


router = APIRouter()


# ============================================
# Schemas
# ============================================

class MerchantCategory(str, Enum):
    """Common merchant categories for simulation."""
    GROCERY = "grocery"
    GYM = "gym"
    RESTAURANT = "restaurant"
    SPORTING_GOODS = "sporting_goods"
    SUPPLEMENTS = "supplements"
    GAS_STATION = "gas_station"
    ONLINE_SHOPPING = "online"
    OTHER = "other"


# MCC codes for each category
MCC_MAPPING = {
    MerchantCategory.GROCERY: "5411",
    MerchantCategory.GYM: "7941",
    MerchantCategory.RESTAURANT: "5812",
    MerchantCategory.SPORTING_GOODS: "5941",
    MerchantCategory.SUPPLEMENTS: "5499",
    MerchantCategory.GAS_STATION: "5541",
    MerchantCategory.ONLINE_SHOPPING: "5999",
    MerchantCategory.OTHER: "5999",
}

# Merchant names for each category
MERCHANT_NAMES = {
    MerchantCategory.GROCERY: ["WHOLE FOODS MARKET", "TRADER JOES", "SPROUTS FARMERS", "SAFEWAY"],
    MerchantCategory.GYM: ["PLANET FITNESS", "EQUINOX", "24 HOUR FITNESS", "GOLDS GYM", "ORANGETHEORY"],
    MerchantCategory.RESTAURANT: ["CHIPOTLE", "SWEETGREEN", "CAVA", "PANERA BREAD"],
    MerchantCategory.SPORTING_GOODS: ["NIKE STORE", "LULULEMON", "DICK'S SPORTING", "REI"],
    MerchantCategory.SUPPLEMENTS: ["GNC", "VITAMIN SHOPPE", "AMAZON SUPPLEMENTS"],
    MerchantCategory.GAS_STATION: ["SHELL", "CHEVRON", "BP", "EXXON"],
    MerchantCategory.ONLINE_SHOPPING: ["AMAZON.COM", "TARGET.COM", "WALMART.COM"],
    MerchantCategory.OTHER: ["MISC MERCHANT"],
}


class SimulateTransactionRequest(BaseModel):
    """Request to simulate a card transaction."""
    amount: Decimal = Field(..., gt=0, le=5000, description="Transaction amount in dollars")
    category: MerchantCategory = Field(default=MerchantCategory.OTHER)
    merchant_name: Optional[str] = Field(None, description="Custom merchant name (optional)")
    card_id: Optional[str] = Field(None, description="Specific card ID (optional, uses first active card)")
    settle_immediately: bool = Field(default=True, description="Automatically settle after authorization")


class SimulateFundingRequest(BaseModel):
    """Request to simulate adding funds."""
    amount: Decimal = Field(..., gt=0, le=10000, description="Amount to add in dollars")


class SimulationResponse(BaseModel):
    """Response from simulation."""
    success: bool
    message: str
    transaction_token: Optional[str] = None
    transaction_id: Optional[str] = None
    amount: Optional[Decimal] = None
    rewards_awarded: Optional[int] = None
    details: Optional[dict] = None


class SimulateStepsRequest(BaseModel):
    """Request to simulate step count sync."""
    steps: int = Field(..., ge=0, le=100000, description="Number of steps")
    date: Optional[str] = Field(None, description="Date in YYYY-MM-DD format (default: today)")


class SimulateMealRequest(BaseModel):
    """Request to simulate a meal log."""
    meal_type: str = Field(default="lunch", description="breakfast, lunch, dinner, or snack")
    is_healthy: bool = Field(default=True, description="Whether the meal is healthy")


# ============================================
# Endpoints
# ============================================

@router.post("/transaction", response_model=SimulationResponse)
async def simulate_transaction(
    request: SimulateTransactionRequest,
    user: AuthenticatedUser = Depends(verify_kyc_approved),
    db: Client = Depends(get_db),
):
    """
    Simulate a card transaction.
    
    This will:
    1. Find the user's card
    2. Simulate an authorization via Lithic
    3. Optionally settle the transaction
    4. Create transaction record in database
    5. Process rewards based on merchant category
    
    Only works in sandbox mode.
    """
    settings = get_settings()
    if settings.app_env == "production":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Simulation endpoints are not available in production"
        )
    
    lithic_service = LithicService()
    
    # Get user's card
    if request.card_id:
        card_result = db.table(Tables.CARDS).select("*").eq(
            "id", request.card_id
        ).eq("user_id", user.user_id).single().execute()
    else:
        # Get first active card
        card_result = db.table(Tables.CARDS).select("*").eq(
            "user_id", user.user_id
        ).eq("status", "active").limit(1).execute()
        
        if card_result.data:
            card_result.data = card_result.data[0]
    
    if not card_result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active card found. Please issue a card first."
        )
    
    card = card_result.data
    # Get the PAN (card number) for simulation - Lithic requires PAN, not token
    card_pan = card.get("card_number")
    lithic_card_token = card.get("lithic_card_token")
    
    print(f"Debug: Card data: {card}")
    print(f"Debug: Card PAN: {card_pan}")
    print(f"Debug: Lithic card token: {lithic_card_token}")
    
    if not card_pan:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Card PAN not found. Available fields: {list(card.keys())}"
        )
    
    # Get MCC and merchant name
    mcc = MCC_MAPPING.get(request.category, "5999")
    if request.merchant_name:
        merchant_name = request.merchant_name
    else:
        import random
        merchant_name = random.choice(MERCHANT_NAMES.get(request.category, ["MERCHANT"]))
    
    amount_cents = int(request.amount * 100)
    
    try:
        # Step 1: Simulate authorization using PAN directly (per Lithic docs)
        print("Debug: Step 1 - Simulating authorization...")
        auth_result = await lithic_service.simulate_authorization_with_pan(
            pan=card_pan,
            amount=amount_cents,
            descriptor=merchant_name,
            mcc=mcc,
        )
        
        transaction_token = auth_result.get("token")
        print(f"Debug: Authorization successful - token: {transaction_token}")
        
        # Step 2: Settle if requested (with retry for timing)
        if request.settle_immediately and transaction_token:
            print("Debug: Step 2 - Simulating clearing...")
            import asyncio
            for attempt in range(3):
                try:
                    # Small delay to allow Lithic to process the authorization
                    if attempt > 0:
                        await asyncio.sleep(0.5)
                    await lithic_service.simulate_clearing(
                        transaction_token=transaction_token,
                        amount=amount_cents,
                    )
                    print("Debug: Clearing successful")
                    break
                except Exception as e:
                    if attempt < 2:
                        print(f"Debug: Clearing attempt {attempt + 1} failed, retrying...")
                    else:
                        print(f"Warning: Clearing failed after 3 attempts (continuing anyway): {e}")
        
        # Step 3: Create transaction record in database
        print("Debug: Step 3 - Creating transaction record...")
        tx_data = {
            "user_id": user.user_id,
            "card_id": card["id"],
            "amount": float(request.amount),
            "type": "debit",
            "category": request.category.value,
            "merchant_name": merchant_name,
            "description": f"Simulated {request.category.value} purchase at {merchant_name}",
            "reward_claimed": False,
        }
        
        tx_result = db.table(Tables.TRANSACTIONS).insert(tx_data).execute()
        transaction_id = tx_result.data[0]["id"] if tx_result.data else None
        print(f"Debug: Transaction created - ID: {transaction_id}")
        
        # Step 3b: Deduct from local wallet balance (for sandbox simulation)
        try:
            wallet_result = db.table(Tables.WALLETS).select("balance").eq("user_id", user.user_id).maybe_single().execute()
            if wallet_result.data:
                current_balance = Decimal(str(wallet_result.data.get("balance", 0)))
                new_balance = max(Decimal("0"), current_balance - request.amount)
                db.table(Tables.WALLETS).update({
                    "balance": float(new_balance),
                    "updated_at": datetime.utcnow().isoformat(),
                }).eq("user_id", user.user_id).execute()
                print(f"Debug: Wallet balance updated: ${current_balance} -> ${new_balance}")
        except Exception as e:
            print(f"Warning: Failed to update wallet balance: {e}")
        
        # Step 4: Process rewards if settled
        rewards_awarded = 0
        if request.settle_immediately and transaction_id:
            print("Debug: Step 4 - Processing rewards...")
            try:
                from ..services.rewards_engine import RewardsEngine
                rewards_engine = RewardsEngine(db)
                
                # Use the correct method name: process_transaction
                reward_result = await rewards_engine.process_transaction(
                    user_id=user.user_id,
                    transaction_id=transaction_id,
                    amount=request.amount,
                    mcc=mcc,
                    merchant_name=merchant_name,
                )
                rewards_awarded = reward_result.get("points_earned", 0)
                print(f"Debug: Rewards awarded: {rewards_awarded}")
                
                # Mark transaction as reward claimed
                db.table(Tables.TRANSACTIONS).update({
                    "reward_claimed": True
                }).eq("id", transaction_id).execute()
            except Exception as e:
                print(f"Warning: Rewards processing failed (continuing): {e}")
                rewards_awarded = 0
        
        print("Debug: Transaction simulation complete!")
        return SimulationResponse(
            success=True,
            message=f"Successfully simulated ${request.amount} transaction at {merchant_name}",
            transaction_token=transaction_token,
            transaction_id=transaction_id,
            amount=request.amount,
            rewards_awarded=rewards_awarded,
            details={
                "category": request.category.value,
                "mcc": mcc,
                "merchant": merchant_name,
                "status": "SETTLED" if request.settle_immediately else "PENDING",
            }
        )
        
    except Exception as e:
        print(f"Error: Simulation failed: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Simulation failed: {str(e)}"
        )


@router.post("/funding", response_model=SimulationResponse)
async def simulate_funding(
    request: SimulateFundingRequest,
    user: AuthenticatedUser = Depends(verify_kyc_approved),
    db: Client = Depends(get_db),
):
    """
    Simulate adding funds to the card.
    
    This directly credits the Lithic account balance in sandbox.
    In production, this would go through ACH.
    """
    settings = get_settings()
    if settings.app_env == "production":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Simulation endpoints are not available in production"
        )
    
    # Get user's Lithic account holder token
    kyc_result = db.table(Tables.KYC_STATUS).select("lithic_account_holder_token").eq(
        "user_id", user.user_id
    ).single().execute()
    
    if not kyc_result.data or not kyc_result.data.get("lithic_account_holder_token"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="KYC not completed"
        )
    
    account_holder_token = kyc_result.data["lithic_account_holder_token"]
    lithic_service = LithicService()
    
    try:
        # Simulate funding via Lithic
        amount_cents = int(request.amount * 100)
        
        result = await lithic_service.simulate_credit(
            account_holder_token=account_holder_token,
            amount=amount_cents,
        )
        
        # Update local wallet balance
        wallet_result = db.table(Tables.WALLETS).select("balance").eq(
            "user_id", user.user_id
        ).maybe_single().execute()
        
        current_balance = Decimal(str(wallet_result.data.get("balance", 0))) if wallet_result.data else Decimal("0")
        new_balance = current_balance + request.amount
        
        db.table(Tables.WALLETS).upsert({
            "user_id": user.user_id,
            "balance": float(new_balance),
            "currency": "USD",
            "updated_at": datetime.utcnow().isoformat(),
        }, on_conflict="user_id").execute()
        
        # Create transaction record (only include schema-valid fields)
        db.table(Tables.TRANSACTIONS).insert({
            "user_id": user.user_id,
            "amount": float(request.amount),
            "type": "credit",
            "category": "funding",
            "description": f"Simulated funding: ${request.amount}",
        }).execute()
        
        return SimulationResponse(
            success=True,
            message=f"Successfully added ${request.amount} to your account",
            amount=request.amount,
            details={
                "previous_balance": float(current_balance),
                "new_balance": float(new_balance),
            }
        )
        
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Funding simulation failed: {str(e)}"
        )


@router.post("/steps", response_model=SimulationResponse)
async def simulate_steps(
    request: SimulateStepsRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Simulate syncing steps from HealthKit.
    
    This creates a steps_log entry and awards points.
    """
    settings = get_settings()
    if settings.app_env == "production":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Simulation endpoints are not available in production"
        )
    
    from datetime import date as date_type
    
    log_date = request.date or date_type.today().isoformat()
    
    # Check if already logged for this date
    existing = db.table("steps_logs").select("id, steps").eq(
        "user_id", user.user_id
    ).eq("date", log_date).maybe_single().execute()
    
    if existing.data:
        # Update existing entry
        db.table("steps_logs").update({
            "steps": request.steps,
            "synced_at": datetime.utcnow().isoformat(),
        }).eq("id", existing.data["id"]).execute()
    else:
        # Create new entry
        db.table("steps_logs").insert({
            "user_id": user.user_id,
            "date": log_date,
            "steps": request.steps,
            "source": "simulation",
        }).execute()
    
    # Award points
    from ..services.rewards_engine import RewardsEngine
    rewards_engine = RewardsEngine(db)
    
    reward_result = await rewards_engine.award_steps_points(
        user_id=user.user_id,
        steps=request.steps,
        date=log_date,
    )
    
    return SimulationResponse(
        success=True,
        message=f"Logged {request.steps:,} steps for {log_date}",
        rewards_awarded=reward_result.get("points_awarded", 0),
        details={
            "date": log_date,
            "steps": request.steps,
            "points_breakdown": reward_result.get("breakdown", {}),
        }
    )


@router.post("/meal", response_model=SimulationResponse)
async def simulate_meal(
    request: SimulateMealRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Simulate logging a meal.
    
    This creates a meal_log entry and awards points for healthy meals.
    """
    settings = get_settings()
    if settings.app_env == "production":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Simulation endpoints are not available in production"
        )
    
    # Create meal log
    meal_data = {
        "user_id": user.user_id,
        "photo_url": "https://placeholder.com/simulated-meal.jpg",
        "meal_type": request.meal_type,
        "is_healthy": request.is_healthy,
        "verified": True,
        "verified_at": datetime.utcnow().isoformat(),
    }
    
    meal_result = db.table("meal_logs").insert(meal_data).execute()
    meal_id = meal_result.data[0]["id"] if meal_result.data else None
    
    # Award points if healthy
    points_awarded = 0
    if request.is_healthy:
        from ..services.rewards_engine import RewardsEngine
        rewards_engine = RewardsEngine(db)
        
        reward_result = await rewards_engine.award_meal_points(
            user_id=user.user_id,
            meal_id=meal_id,
            is_healthy=True,
            meal_type=request.meal_type,
        )
        points_awarded = reward_result.get("points_awarded", 0)
        
        # Update meal log with points
        db.table("meal_logs").update({
            "points_awarded": points_awarded,
        }).eq("id", meal_id).execute()
    
    return SimulationResponse(
        success=True,
        message=f"Logged {request.meal_type} meal" + (" (healthy!)" if request.is_healthy else ""),
        rewards_awarded=points_awarded,
        details={
            "meal_type": request.meal_type,
            "is_healthy": request.is_healthy,
            "meal_id": meal_id,
        }
    )


@router.get("/status")
async def get_simulation_status(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get current status for simulation (balance, cards, etc).
    
    Useful for the simulation UI to show current state.
    """
    settings = get_settings()
    
    # Get wallet balance
    wallet = db.table(Tables.WALLETS).select("balance").eq(
        "user_id", user.user_id
    ).maybe_single().execute()
    
    # Get cards
    cards = db.table(Tables.CARDS).select("id, card_type, status, last_four").eq(
        "user_id", user.user_id
    ).execute()
    
    # Get KYC status
    kyc = db.table(Tables.KYC_STATUS).select("status").eq(
        "user_id", user.user_id
    ).maybe_single().execute()
    
    # Get rewards balance
    rewards = db.table(Tables.REWARD_BALANCES).select("total_points, lifetime_points").eq(
        "user_id", user.user_id
    ).maybe_single().execute()
    
    # Get recent transactions count
    tx_count = db.table(Tables.TRANSACTIONS).select("id", count="exact").eq(
        "user_id", user.user_id
    ).execute()
    
    return {
        "sandbox_mode": settings.app_env != "production",
        "user_id": user.user_id,
        "wallet_balance": wallet.data.get("balance", 0) if wallet.data else 0,
        "cards": cards.data or [],
        "kyc_status": kyc.data.get("status") if kyc.data else "NOT_SUBMITTED",
        "total_points": rewards.data.get("total_points", 0) if rewards.data else 0,
        "lifetime_points": rewards.data.get("lifetime_points", 0) if rewards.data else 0,
        "transaction_count": tx_count.count or 0,
        "available_simulations": [
            {"name": "transaction", "description": "Simulate card purchase"},
            {"name": "funding", "description": "Add funds to card"},
            {"name": "steps", "description": "Log step count"},
            {"name": "meal", "description": "Log a meal"},
        ]
    }
