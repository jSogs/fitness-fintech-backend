"""Wallet and funding endpoints for Lithic-integrated bank funding."""

from fastapi import APIRouter, Depends, HTTPException, status, Query
from supabase import Client
from datetime import datetime
from typing import List, Optional
from decimal import Decimal
from pydantic import BaseModel, Field
from enum import Enum

from ..database import get_db, Tables
from ..dependencies import get_current_user, verify_kyc_approved, AuthenticatedUser
from ..services.lithic_service import get_lithic_service
from ..services.notification_service import get_notification_service


router = APIRouter()


# ============================================
# Enums
# ============================================

class BankAccountType(str, Enum):
    CHECKING = "CHECKING"
    SAVINGS = "SAVINGS"


class FundingStatus(str, Enum):
    PENDING = "PENDING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class FundingDirection(str, Enum):
    DEPOSIT = "DEPOSIT"  # Bank → Card (ACH pull)
    WITHDRAW = "WITHDRAW"  # Card → Bank (ACH push)


# ============================================
# Request/Response Schemas
# ============================================

class WalletBalanceResponse(BaseModel):
    """Wallet balance information."""
    available_balance: Decimal
    pending_balance: Decimal
    currency: str = "USD"
    last_updated: datetime


class LinkBankAccountRequest(BaseModel):
    """Request to link a bank account manually or via Plaid."""
    # For Plaid integration
    plaid_processor_token: Optional[str] = Field(None, description="Plaid processor token for instant verification")
    
    # For manual/micro-deposit verification
    routing_number: Optional[str] = Field(None, pattern=r"^\d{9}$", description="9-digit routing number")
    account_number: Optional[str] = Field(None, description="Bank account number")
    account_type: Optional[BankAccountType] = Field(default=BankAccountType.CHECKING)
    account_name: Optional[str] = Field(None, description="Nickname for the account")


class BankAccountResponse(BaseModel):
    """Linked bank account information."""
    id: str
    lithic_token: str
    account_name: Optional[str]
    account_type: str
    last_four: str
    routing_number: str
    verification_status: str  # PENDING, VERIFIED, FAILED
    created_at: datetime


class InitiateFundingRequest(BaseModel):
    """Request to initiate a funding transfer."""
    bank_account_id: Optional[str] = Field(None, description="ID of the linked bank account (optional in sandbox)")
    amount: Decimal = Field(..., gt=0, le=10000, description="Amount to transfer (max $10,000)")
    direction: FundingDirection = Field(default=FundingDirection.DEPOSIT)
    simulate: bool = Field(default=False, description="Use simulated funding (sandbox only)")


class FundingTransferResponse(BaseModel):
    """Funding transfer information."""
    id: str
    lithic_token: Optional[str]
    bank_account_id: str
    amount: Decimal
    direction: str
    status: str
    created_at: datetime
    completed_at: Optional[datetime] = None
    failure_reason: Optional[str] = None


class VerifyMicroDepositsRequest(BaseModel):
    """Request to verify micro-deposit amounts."""
    bank_account_id: str
    amount1: Decimal = Field(..., description="First micro-deposit amount (e.g., 0.12)")
    amount2: Decimal = Field(..., description="Second micro-deposit amount (e.g., 0.34)")


# ============================================
# Endpoints
# ============================================

@router.get("/balance", response_model=WalletBalanceResponse)
async def get_wallet_balance(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get the user's wallet/card balance.
    
    In sandbox: reads directly from local database.
    In production: fetches from Lithic, falls back to local DB.
    """
    from ..config import get_settings
    from ..services.lithic_service import LithicService
    
    settings = get_settings()
    
    available_balance = Decimal("0.00")
    pending_balance = Decimal("0.00")
    last_updated = datetime.utcnow()
    
    # Helper to get local balance
    def get_local_balance():
        print(f"Debug: Querying wallet for user_id: {user.user_id}")
        wallet_result = db.table(Tables.WALLETS).select("*").eq("user_id", user.user_id).maybe_single().execute()
        print(f"Debug: Wallet query result: {wallet_result.data}")
        if wallet_result.data:
            balance = Decimal(str(wallet_result.data.get("balance", 0)))
            print(f"Debug: Found balance: {balance}")
            return (
                balance,
                wallet_result.data.get("updated_at", datetime.utcnow())
            )
        print("Debug: No wallet found, returning 0.00")
        return Decimal("0.00"), datetime.utcnow()
    
    # In sandbox/development, just use local DB
    if settings.app_env != "production":
        print(f"Debug: Using sandbox mode (app_env={settings.app_env})")
        available_balance, last_updated = get_local_balance()
        print(f"Debug: Returning balance: {available_balance}")
        return WalletBalanceResponse(
            available_balance=available_balance,
            pending_balance=pending_balance,
            currency="USD",
            last_updated=last_updated,
        )
    
    # Production: Try Lithic first, fall back to local
    kyc_result = db.table(Tables.KYC_STATUS).select("lithic_account_holder_token").eq(
        "user_id", user.user_id
    ).maybe_single().execute()
    
    if kyc_result.data and kyc_result.data.get("lithic_account_holder_token"):
        account_holder_token = kyc_result.data["lithic_account_holder_token"]
        lithic_service = LithicService()
        
        try:
            financial_account = await lithic_service.get_account_holder_financial_account(account_holder_token)
            
            if financial_account and financial_account.get("token"):
                account_token = financial_account["token"]
                balance_data = await lithic_service.get_account_balance(account_token=account_token)
                
                # Lithic returns amounts in cents
                available_balance = Decimal(str(balance_data.get("available_amount", 0))) / 100
                pending_balance = Decimal(str(balance_data.get("pending_amount", 0))) / 100
                
                # Sync to local database
                db.table(Tables.WALLETS).upsert({
                    "user_id": user.user_id,
                    "balance": float(available_balance),
                    "currency": "USD",
                    "updated_at": datetime.utcnow().isoformat(),
                }, on_conflict="user_id").execute()
            else:
                available_balance, last_updated = get_local_balance()
        except Exception as e:
            print(f"Info: Using local balance (Lithic error: {e})")
            available_balance, last_updated = get_local_balance()
    else:
        available_balance, last_updated = get_local_balance()
    
    return WalletBalanceResponse(
        available_balance=available_balance,
        pending_balance=pending_balance,
        currency="USD",
        last_updated=last_updated,
    )


@router.post("/bank-accounts", response_model=BankAccountResponse)
async def link_bank_account(
    request: LinkBankAccountRequest,
    user: AuthenticatedUser = Depends(verify_kyc_approved),
    db: Client = Depends(get_db),
):
    """
    Link a bank account for funding.
    
    Two options:
    1. **Plaid** (recommended): Pass `plaid_processor_token` from Plaid Link
    2. **Manual**: Pass `routing_number` and `account_number` (requires micro-deposit verification)
    
    KYC must be approved before linking bank accounts.
    """
    from ..services.lithic_service import LithicService
    lithic_service = LithicService()
    
    # Get user's Lithic account holder token
    kyc_result = db.table(Tables.KYC_STATUS).select("lithic_account_holder_token").eq(
        "user_id", user.user_id
    ).single().execute()
    
    if not kyc_result.data or not kyc_result.data.get("lithic_account_holder_token"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="KYC not completed. Please complete identity verification first."
        )
    
    # Get user's card to find the Lithic card token
    card_result = db.table(Tables.CARDS).select("lithic_card_token, lithic_account_token").eq(
        "user_id", user.user_id
    ).eq("status", "active").limit(1).execute()
    
    card_lithic_token = None
    if card_result.data:
        card_lithic_token = card_result.data[0].get("lithic_card_token")
        account_token = card_result.data[0].get("lithic_account_token")
        print(f"Debug: Found lithic_card_token: {card_lithic_token}")
        print(f"Debug: Found lithic_account_token: {account_token}")
    
    account_holder_token = kyc_result.data["lithic_account_holder_token"]
    
    try:
        if request.plaid_processor_token:
            # Create external bank account via Plaid processor token
            external_account = await lithic_service.create_external_bank_account_plaid(
                account_holder_token=account_holder_token,
                processor_token=request.plaid_processor_token,
                card_token=card_lithic_token,
            )
            verification_status = "VERIFIED"  # Plaid accounts are pre-verified
        else:
            # Manual bank account linking
            if not request.routing_number or not request.account_number:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Either plaid_processor_token or routing_number + account_number required"
                )
            
            external_account = await lithic_service.create_external_bank_account_manual(
                account_holder_token=account_holder_token,
                routing_number=request.routing_number,
                account_number=request.account_number,
                account_type=request.account_type.value,
                account_name=request.account_name,
                card_token=card_lithic_token,
            )
            verification_status = "PENDING"  # Requires micro-deposit verification
        
        # Store in database
        bank_account_data = {
            "user_id": user.user_id,
            "lithic_token": external_account.get("token"),
            "account_name": request.account_name or "Bank Account",
            "account_type": request.account_type.value if request.account_type else "CHECKING",
            "last_four": external_account.get("last_four", "****"),
            "routing_number": request.routing_number or external_account.get("routing_number", ""),
            "verification_status": verification_status,
        }
        
        result = db.table("bank_accounts").insert(bank_account_data).execute()
        bank_account = result.data[0]
        
        return BankAccountResponse(
            id=bank_account["id"],
            lithic_token=bank_account["lithic_token"],
            account_name=bank_account["account_name"],
            account_type=bank_account["account_type"],
            last_four=bank_account["last_four"],
            routing_number=bank_account["routing_number"][:4] + "*****",  # Mask routing number
            verification_status=bank_account["verification_status"],
            created_at=bank_account["created_at"],
        )
        
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to link bank account: {str(e)}"
        )


@router.get("/bank-accounts", response_model=List[BankAccountResponse])
async def list_bank_accounts(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    List all linked bank accounts for the user.
    """
    result = db.table("bank_accounts").select("*").eq("user_id", user.user_id).execute()
    
    return [
        BankAccountResponse(
            id=ba["id"],
            lithic_token=ba["lithic_token"],
            account_name=ba.get("account_name"),
            account_type=ba["account_type"],
            last_four=ba["last_four"],
            routing_number=ba["routing_number"][:4] + "*****" if ba.get("routing_number") else "*****",
            verification_status=ba["verification_status"],
            created_at=ba["created_at"],
        )
        for ba in result.data
    ]


@router.delete("/bank-accounts/{bank_account_id}")
async def remove_bank_account(
    bank_account_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Remove a linked bank account.
    """
    # Verify ownership
    result = db.table("bank_accounts").select("*").eq(
        "id", bank_account_id
    ).eq("user_id", user.user_id).execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bank account not found"
        )
    
    # Delete from database
    db.table("bank_accounts").delete().eq("id", bank_account_id).execute()
    
    return {"success": True, "message": "Bank account removed"}


@router.post("/bank-accounts/{bank_account_id}/verify", response_model=BankAccountResponse)
async def verify_micro_deposits(
    bank_account_id: str,
    request: VerifyMicroDepositsRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Verify a manually-linked bank account using micro-deposit amounts.
    
    After linking a bank account manually, Lithic sends two small deposits.
    The user must enter those amounts to verify ownership.
    """
    # Get bank account
    result = db.table("bank_accounts").select("*").eq(
        "id", bank_account_id
    ).eq("user_id", user.user_id).single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bank account not found"
        )
    
    bank_account = result.data
    
    if bank_account["verification_status"] == "VERIFIED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Bank account is already verified"
        )
    
    lithic_service = get_lithic_service()
    
    try:
        # Verify with Lithic
        await lithic_service.verify_micro_deposits(
            external_bank_account_token=bank_account["lithic_token"],
            amount1=float(request.amount1),
            amount2=float(request.amount2),
        )
        
        # Update verification status
        db.table("bank_accounts").update({
            "verification_status": "VERIFIED"
        }).eq("id", bank_account_id).execute()
        
        bank_account["verification_status"] = "VERIFIED"
        
        return BankAccountResponse(
            id=bank_account["id"],
            lithic_token=bank_account["lithic_token"],
            account_name=bank_account.get("account_name"),
            account_type=bank_account["account_type"],
            last_four=bank_account["last_four"],
            routing_number=bank_account["routing_number"][:4] + "*****",
            verification_status="VERIFIED",
            created_at=bank_account["created_at"],
        )
        
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Verification failed: {str(e)}"
        )


@router.post("/fund", response_model=FundingTransferResponse)
async def initiate_funding(
    request: InitiateFundingRequest,
    user: AuthenticatedUser = Depends(verify_kyc_approved),
    db: Client = Depends(get_db),
):
    """
    Initiate a funding transfer.
    
    - **DEPOSIT**: Add funds to card
    - **WITHDRAW**: Remove funds from card
    
    In sandbox mode with `simulate=true`, this directly updates the balance
    without requiring a linked bank account.
    """
    from ..config import get_settings
    settings = get_settings()
    
    # Simulated funding mode (for sandbox/testing)
    if request.simulate or settings.app_env != "production":
        return await _simulate_funding(request, user, db)
    
    # Real ACH funding (requires linked bank account)
    if not request.bank_account_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="bank_account_id is required for real funding. Use simulate=true for sandbox."
        )
    
    # Get bank account
    ba_result = db.table("bank_accounts").select("*").eq(
        "id", request.bank_account_id
    ).eq("user_id", user.user_id).single().execute()
    
    if not ba_result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bank account not found"
        )
    
    bank_account = ba_result.data
    
    if bank_account["verification_status"] != "VERIFIED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Bank account must be verified before funding"
        )
    
    # Check withdrawal limits
    if request.direction == FundingDirection.WITHDRAW:
        wallet = db.table(Tables.WALLETS).select("balance").eq("user_id", user.user_id).single().execute()
        if wallet.data:
            current_balance = Decimal(str(wallet.data.get("balance", 0)))
            if request.amount > current_balance:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Insufficient balance. Available: ${current_balance}"
                )
    
    lithic_service = get_lithic_service()
    
    try:
        # Initiate ACH transfer via Lithic
        if request.direction == FundingDirection.DEPOSIT:
            transfer = await lithic_service.create_ach_funding(
                external_bank_account_token=bank_account["lithic_token"],
                amount=int(request.amount * 100),
                direction="CREDIT",
            )
        else:
            transfer = await lithic_service.create_ach_funding(
                external_bank_account_token=bank_account["lithic_token"],
                amount=int(request.amount * 100),
                direction="DEBIT",
            )
        
        # Store transfer record
        transfer_data = {
            "user_id": user.user_id,
            "bank_account_id": request.bank_account_id,
            "lithic_token": transfer.get("token"),
            "amount": float(request.amount),
            "direction": request.direction.value,
            "status": "PENDING",
        }
        
        result = db.table("funding_transfers").insert(transfer_data).execute()
        funding_record = result.data[0]
        
        return FundingTransferResponse(
            id=funding_record["id"],
            lithic_token=funding_record.get("lithic_token"),
            bank_account_id=funding_record["bank_account_id"],
            amount=Decimal(str(funding_record["amount"])),
            direction=funding_record["direction"],
            status=funding_record["status"],
            created_at=funding_record["created_at"],
        )
        
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to initiate transfer: {str(e)}"
        )


@router.get("/transfers", response_model=List[FundingTransferResponse])
async def list_funding_transfers(
    limit: int = Query(default=20, ge=1, le=100),
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    List funding transfer history.
    """
    result = db.table("funding_transfers").select("*").eq(
        "user_id", user.user_id
    ).order("created_at", desc=True).limit(limit).execute()
    
    return [
        FundingTransferResponse(
            id=t["id"],
            lithic_token=t.get("lithic_token"),
            bank_account_id=t["bank_account_id"],
            amount=Decimal(str(t["amount"])),
            direction=t["direction"],
            status=t["status"],
            created_at=t["created_at"],
            completed_at=t.get("completed_at"),
            failure_reason=t.get("failure_reason"),
        )
        for t in result.data
    ]


@router.get("/transfers/{transfer_id}", response_model=FundingTransferResponse)
async def get_funding_transfer(
    transfer_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Client = Depends(get_db),
):
    """
    Get details of a specific funding transfer.
    """
    result = db.table("funding_transfers").select("*").eq(
        "id", transfer_id
    ).eq("user_id", user.user_id).single().execute()
    
    if not result.data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transfer not found"
        )
    
    t = result.data
    
    return FundingTransferResponse(
        id=t["id"],
        lithic_token=t.get("lithic_token"),
        bank_account_id=t["bank_account_id"],
        amount=Decimal(str(t["amount"])),
        direction=t["direction"],
        status=t["status"],
        created_at=t["created_at"],
        completed_at=t.get("completed_at"),
        failure_reason=t.get("failure_reason"),
    )


# ============================================
# Simulated Funding (Sandbox Mode)
# ============================================

async def _simulate_funding(
    request: InitiateFundingRequest,
    user,
    db,
) -> FundingTransferResponse:
    """
    Simulate funding for sandbox/testing.
    
    This directly updates the wallet balance without actual ACH transfer.
    Useful for testing when Lithic doesn't support external bank accounts.
    """
    import uuid
    
    print(f"Debug: Starting simulated funding for user {user.user_id}, amount: ${request.amount}")
    
    # Get current wallet balance
    wallet_result = db.table(Tables.WALLETS).select("balance").eq(
        "user_id", user.user_id
    ).maybe_single().execute()
    
    current_balance = Decimal(str(wallet_result.data.get("balance", 0))) if wallet_result.data else Decimal("0")
    print(f"Debug: Current balance: ${current_balance}")
    
    # Calculate new balance
    if request.direction == FundingDirection.DEPOSIT:
        new_balance = current_balance + request.amount
    else:
        if request.amount > current_balance:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Insufficient balance. Available: ${current_balance}"
            )
        new_balance = current_balance - request.amount
    
    print(f"Debug: New balance will be: ${new_balance}")
    
    # Update wallet balance
    try:
        upsert_result = db.table(Tables.WALLETS).upsert({
            "user_id": user.user_id,
            "balance": float(new_balance),
            "currency": "USD",
            "updated_at": datetime.utcnow().isoformat(),
        }, on_conflict="user_id").execute()
        print(f"Debug: Wallet upsert result: {upsert_result.data}")
    except Exception as e:
        print(f"Error: Wallet upsert failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update wallet: {str(e)}"
        )
    
    # Create a simulated transfer record
    transfer_id = str(uuid.uuid4())
    transfer_data = {
        "id": transfer_id,
        "user_id": user.user_id,
        "bank_account_id": request.bank_account_id or "SIMULATED",
        "lithic_token": f"sim_{transfer_id[:8]}",
        "amount": float(request.amount),
        "direction": request.direction.value,
        "status": "COMPLETED",
        "completed_at": datetime.utcnow().isoformat(),
    }
    
    try:
        db.table("funding_transfers").insert(transfer_data).execute()
    except Exception as e:
        # Table might not exist, that's ok for simulation
        print(f"Info: funding_transfers insert skipped: {e}")
    
    # Also create a transaction record (without status column - not in schema)
    try:
        db.table(Tables.TRANSACTIONS).insert({
            "user_id": user.user_id,
            "amount": float(request.amount),
            "type": "credit" if request.direction == FundingDirection.DEPOSIT else "debit",
            "category": "funding",
            "description": f"Simulated {'deposit' if request.direction == FundingDirection.DEPOSIT else 'withdrawal'}: ${request.amount}",
        }).execute()
        print(f"Debug: Transaction record created")
    except Exception as e:
        print(f"Warning: Transaction insert failed: {e}")
    
    print(f"Debug: Simulated funding complete! New balance: ${new_balance}")
    
    # Send notification
    try:
        notifier = get_notification_service(db)
        await notifier.funding_completed(
            user_id=user.user_id,
            amount=float(request.amount),
            direction=request.direction.value,
        )
    except Exception:
        pass
    
    return FundingTransferResponse(
        id=transfer_id,
        lithic_token=f"sim_{transfer_id[:8]}",
        bank_account_id=request.bank_account_id or "SIMULATED",
        amount=request.amount,
        direction=request.direction.value,
        status="COMPLETED",
        created_at=datetime.utcnow(),
        completed_at=datetime.utcnow(),
    )
