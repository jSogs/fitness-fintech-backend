"""Webhook endpoints for receiving Lithic transaction events."""

from fastapi import APIRouter, Request, HTTPException, status, Depends, Header
from supabase import Client
from decimal import Decimal
from datetime import datetime
from typing import Optional
import json
import logging

from ..database import get_db, Tables
from ..services.lithic_service import LithicService, get_lithic_service
from ..services.rewards_engine import RewardsEngine, get_rewards_engine
from ..config import get_settings

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/lithic")
async def lithic_webhook(
    request: Request,
    db: Client = Depends(get_db),
    lithic_signature: Optional[str] = Header(None, alias="Lithic-Signature"),
    lithic_timestamp: Optional[str] = Header(None, alias="Lithic-Timestamp"),
):
    """
    Receive and process Lithic webhook events.
    
    This endpoint handles:
    - card_transaction.updated: Process new and updated transactions
    - account_holder.verification: KYC status updates
    - card.created, card.converted: Card status updates
    
    Webhook events trigger:
    1. Transaction storage/update in database
    2. Rewards calculation for settled transactions
    3. KYC status updates
    """
    settings = get_settings()
    lithic_service = get_lithic_service()
    
    # Get raw body for signature verification
    body = await request.body()
    
    # Verify webhook signature (skip in development if no secret)
    if settings.lithic_webhook_secret:
        if not lithic_signature or not lithic_timestamp:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing webhook signature headers"
            )
        
        if not lithic_service.verify_webhook_signature(body, lithic_signature, lithic_timestamp):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid webhook signature"
            )
    
    # Parse payload
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload"
        )
    
    event_type = payload.get("event_type", "")
    event_payload = payload.get("payload", {})
    
    logger.info(f"Received Lithic webhook: {event_type}")
    
    try:
        # Handle different event types
        if event_type == "card_transaction.updated":
            await _handle_transaction_event(db, event_payload)
        elif event_type.startswith("account_holder."):
            await _handle_account_holder_event(db, event_type, event_payload)
        elif event_type.startswith("card."):
            await _handle_card_event(db, event_type, event_payload)
        else:
            logger.info(f"Unhandled event type: {event_type}")
        
        return {"status": "ok", "event_type": event_type}
        
    except Exception as e:
        logger.error(f"Error processing webhook: {str(e)}")
        # Return 200 to prevent Lithic from retrying
        # Log the error for investigation
        return {"status": "error", "message": str(e)}


async def _handle_transaction_event(db: Client, payload: dict):
    """
    Handle card_transaction.updated events.
    
    Transaction lifecycle:
    1. PENDING: Authorization received, funds held
    2. SETTLED: Transaction cleared, funds transferred
    3. DECLINED: Authorization denied
    4. VOIDED: Authorization cancelled before settlement
    """
    transaction_token = payload.get("token")
    transaction_status = payload.get("status", "PENDING")
    result = payload.get("result", "APPROVED")
    
    # Get card token to find user
    card_token = payload.get("card_token")
    if not card_token:
        logger.warning(f"Transaction {transaction_token} has no card_token")
        return
    
    # Find the card and user
    card_result = db.table(Tables.CARDS).select("user_id, id").eq("lithic_card_token", card_token).execute()
    
    if not card_result.data:
        logger.warning(f"Card not found for token: {card_token}")
        return
    
    card = card_result.data[0]
    user_id = card["user_id"]
    card_id = card["id"]
    
    # Extract transaction details
    amount = Decimal(str(payload.get("amount", 0))) / 100  # Lithic uses cents
    settled_amount = payload.get("settled_amount")
    if settled_amount is not None:
        settled_amount = Decimal(str(settled_amount)) / 100
    
    merchant = payload.get("merchant", {})
    merchant_name = merchant.get("descriptor", "")
    mcc = merchant.get("mcc", "")
    
    # Determine if this is a refund (negative amount or specific result)
    is_refund = amount < 0 or result in ["CREDIT", "REFUND"]
    
    # Map status
    status_mapping = {
        "PENDING": "PENDING",
        "SETTLED": "SETTLED",
        "DECLINED": "DECLINED",
        "VOIDED": "VOIDED",
    }
    mapped_status = status_mapping.get(transaction_status, "PENDING")
    if is_refund:
        mapped_status = "REFUND"
    
    # Check if transaction already exists
    existing = db.table(Tables.TRANSACTIONS).select("id, status, reward_claimed").eq(
        "lithic_token", transaction_token
    ).execute()
    
    transaction_data = {
        "user_id": user_id,
        "card_id": card_id,
        "lithic_token": transaction_token,
        "amount": float(abs(amount)),
        "settled_amount": float(settled_amount) if settled_amount else None,
        "type": "credit" if is_refund else "debit",
        "status": mapped_status,
        "mcc": mcc,
        "merchant_name": merchant_name,
        "category": _categorize_mcc(mcc),
        "description": f"{'Refund from' if is_refund else 'Purchase at'} {merchant_name}",
    }
    
    if existing.data:
        # Update existing transaction
        txn_record = existing.data[0]
        transaction_id = txn_record["id"]
        old_status = txn_record["status"]
        reward_claimed = txn_record.get("reward_claimed", False)
        
        db.table(Tables.TRANSACTIONS).update(transaction_data).eq("id", transaction_id).execute()
        
        # Process rewards if newly settled and not already claimed
        if mapped_status == "SETTLED" and old_status != "SETTLED" and not reward_claimed:
            await _process_rewards(db, user_id, transaction_id, amount, mcc, merchant_name, is_refund)
            db.table(Tables.TRANSACTIONS).update({"reward_claimed": True}).eq("id", transaction_id).execute()
            
    else:
        # Insert new transaction
        result = db.table(Tables.TRANSACTIONS).insert(transaction_data).execute()
        transaction_id = result.data[0]["id"]
        
        # Process rewards if settled
        if mapped_status == "SETTLED":
            await _process_rewards(db, user_id, transaction_id, amount, mcc, merchant_name, is_refund)
            db.table(Tables.TRANSACTIONS).update({"reward_claimed": True}).eq("id", transaction_id).execute()


async def _process_rewards(
    db: Client,
    user_id: str,
    transaction_id: str,
    amount: Decimal,
    mcc: str,
    merchant_name: str,
    is_refund: bool,
):
    """Process rewards for a settled transaction."""
    rewards_engine = get_rewards_engine(db)
    
    result = await rewards_engine.process_transaction(
        user_id=user_id,
        transaction_id=transaction_id,
        amount=amount,
        mcc=mcc,
        merchant_name=merchant_name,
        is_refund=is_refund,
    )
    
    logger.info(
        f"Processed rewards for transaction {transaction_id}: "
        f"points={result['points_earned']}, cashback={result['cashback_earned']}"
    )


async def _handle_account_holder_event(db: Client, event_type: str, payload: dict):
    """Handle account holder (KYC) events."""
    account_holder_token = payload.get("token")
    new_status = payload.get("status")
    
    if not account_holder_token:
        return
    
    # Find user by account holder token
    kyc_result = db.table(Tables.KYC_STATUS).select("user_id").eq(
        "lithic_account_holder_token", account_holder_token
    ).execute()
    
    if not kyc_result.data:
        logger.warning(f"KYC record not found for account holder: {account_holder_token}")
        return
    
    user_id = kyc_result.data[0]["user_id"]
    
    # Update KYC status
    update_data = {
        "status": new_status,
        "status_reasons": payload.get("status_reasons"),
    }
    
    if new_status == "ACCEPTED":
        update_data["verified_at"] = datetime.utcnow().isoformat()
    
    db.table(Tables.KYC_STATUS).update(update_data).eq("user_id", user_id).execute()
    
    logger.info(f"Updated KYC status for user {user_id}: {new_status}")


async def _handle_card_event(db: Client, event_type: str, payload: dict):
    """Handle card status events."""
    card_token = payload.get("token")
    new_state = payload.get("state")
    
    if not card_token or not new_state:
        return
    
    # Map Lithic state to our status
    state_mapping = {
        "OPEN": "active",
        "PAUSED": "frozen",
        "CLOSED": "cancelled",
    }
    mapped_status = state_mapping.get(new_state, "active")
    
    # Update card status
    db.table(Tables.CARDS).update({"status": mapped_status}).eq(
        "lithic_card_token", card_token
    ).execute()
    
    logger.info(f"Updated card {card_token} status: {mapped_status}")


def _categorize_mcc(mcc: str) -> str:
    """Simple MCC categorization for display purposes."""
    mcc = str(mcc)
    
    categories = {
        "7941": "Fitness",
        "7999": "Recreation",
        "7997": "Fitness",
        "5655": "Apparel",
        "5941": "Sporting Goods",
        "5499": "Health & Supplements",
        "5812": "Restaurants",
        "5814": "Fast Food",
        "5411": "Groceries",
        "5912": "Pharmacy",
        "5311": "Department Store",
        "5651": "Clothing",
    }
    
    return categories.get(mcc, "General")
