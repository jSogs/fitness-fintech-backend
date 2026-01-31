"""Plaid integration endpoints for bank account linking."""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from typing import Optional
import httpx

from ..config import get_settings
from ..dependencies import get_current_user, AuthenticatedUser


router = APIRouter()


class CreateLinkTokenRequest(BaseModel):
    """Request to create a Plaid Link token."""
    pass  # No params needed, user info comes from auth


class LinkTokenResponse(BaseModel):
    """Response with Plaid Link token."""
    link_token: str
    expiration: str


class ExchangeTokenRequest(BaseModel):
    """Request to exchange Plaid public token."""
    public_token: str
    account_id: str  # Selected account from Plaid Link


class ProcessorTokenResponse(BaseModel):
    """Response with processor token for Lithic."""
    processor_token: str
    account_name: Optional[str]
    account_mask: str  # Last 4 digits
    account_type: str
    routing_number: Optional[str] = None
    account_number: Optional[str] = None


@router.post("/link-token", response_model=LinkTokenResponse)
async def create_link_token(
    user: AuthenticatedUser = Depends(get_current_user),
):
    """
    Create a Plaid Link token for the frontend.
    
    The frontend uses this token to open Plaid Link UI
    where users can securely connect their bank accounts.
    """
    settings = get_settings()
    
    if not settings.plaid_client_id or not settings.plaid_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Plaid is not configured. Please set PLAID_CLIENT_ID and PLAID_SECRET."
        )
    
    plaid_url = f"https://{settings.plaid_environment}.plaid.com/link/token/create"
    
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                plaid_url,
                json={
                    "client_id": settings.plaid_client_id,
                    "secret": settings.plaid_secret,
                    "user": {
                        "client_user_id": user.user_id,
                    },
                    "client_name": "Fitness Rewards Card",
                    "products": ["auth"],  # Auth product for account/routing numbers
                    "country_codes": ["US"],
                    "language": "en",
                },
                headers={"Content-Type": "application/json"},
                timeout=30.0,
            )
            
            if response.status_code != 200:
                error_data = response.json()
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Plaid error: {error_data.get('error_message', 'Unknown error')}"
                )
            
            data = response.json()
            
            return LinkTokenResponse(
                link_token=data["link_token"],
                expiration=data["expiration"],
            )
            
    except httpx.RequestError as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Failed to connect to Plaid: {str(e)}"
        )


@router.post("/exchange-token", response_model=ProcessorTokenResponse)
async def exchange_public_token(
    request: ExchangeTokenRequest,
    user: AuthenticatedUser = Depends(get_current_user),
):
    """
    Exchange Plaid public token for a Lithic processor token.
    
    After the user completes Plaid Link, the frontend sends the public_token
    and selected account_id here. We:
    1. Exchange public_token for access_token
    2. Create a processor token for Lithic
    3. Return the processor token to use with /wallet/bank-accounts
    """
    settings = get_settings()
    
    if not settings.plaid_client_id or not settings.plaid_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Plaid is not configured"
        )
    
    plaid_base = f"https://{settings.plaid_environment}.plaid.com"
    
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            # Step 1: Exchange public token for access token
            exchange_response = await client.post(
                f"{plaid_base}/item/public_token/exchange",
                json={
                    "client_id": settings.plaid_client_id,
                    "secret": settings.plaid_secret,
                    "public_token": request.public_token,
                },
            )
            
            if exchange_response.status_code != 200:
                error_data = exchange_response.json()
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Failed to exchange token: {error_data.get('error_message', 'Unknown error')}"
                )
            
            access_token = exchange_response.json()["access_token"]
            
            # Step 2: Get account info
            accounts_response = await client.post(
                f"{plaid_base}/accounts/get",
                json={
                    "client_id": settings.plaid_client_id,
                    "secret": settings.plaid_secret,
                    "access_token": access_token,
                },
            )
            
            account_info = None
            if accounts_response.status_code == 200:
                accounts = accounts_response.json().get("accounts", [])
                for acc in accounts:
                    if acc["account_id"] == request.account_id:
                        account_info = acc
                        break
            
            # Step 2b: Get account/routing numbers (Auth product)
            routing_number = None
            account_number = None
            auth_response = await client.post(
                f"{plaid_base}/auth/get",
                json={
                    "client_id": settings.plaid_client_id,
                    "secret": settings.plaid_secret,
                    "access_token": access_token,
                },
            )
            if auth_response.status_code == 200:
                numbers = auth_response.json().get("numbers", {})
                ach_numbers = numbers.get("ach", [])
                for entry in ach_numbers:
                    if entry.get("account_id") == request.account_id:
                        routing_number = entry.get("routing")
                        account_number = entry.get("account")
                        break

            # Step 3: Create processor token for Lithic
            processor_response = await client.post(
                f"{plaid_base}/processor/token/create",
                json={
                    "client_id": settings.plaid_client_id,
                    "secret": settings.plaid_secret,
                    "access_token": access_token,
                    "account_id": request.account_id,
                    "processor": "lithic",  # Lithic is a supported processor
                },
            )
            
            if processor_response.status_code != 200:
                error_data = processor_response.json()
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Failed to create processor token: {error_data.get('error_message', 'Unknown error')}"
                )
            
            processor_token = processor_response.json()["processor_token"]
            
            return ProcessorTokenResponse(
                processor_token=processor_token,
                account_name=account_info.get("name") if account_info else None,
                account_mask=account_info.get("mask", "****") if account_info else "****",
                account_type=account_info.get("subtype", "checking").upper() if account_info else "CHECKING",
                routing_number=routing_number,
                account_number=account_number,
            )
            
    except httpx.RequestError as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Failed to connect to Plaid: {str(e)}"
        )
