"""Supabase database client setup."""

from functools import lru_cache
from supabase import create_client, Client
from .config import get_settings


@lru_cache()
def get_supabase_client() -> Client:
    """Get cached Supabase client instance using service role key."""
    settings = get_settings()
    return create_client(
        settings.supabase_url,
        settings.supabase_service_key
    )


def get_db() -> Client:
    """Dependency to get Supabase client for route handlers."""
    return get_supabase_client()


# Table names as constants
class Tables:
    PROFILES = "profiles"
    CARDS = "cards"
    TRANSACTIONS = "transactions"
    REWARDS = "rewards"
    REWARD_BALANCES = "reward_balances"
    CASHBACK_BALANCES = "cashback_balances"
    WEEKLY_SPENDING = "weekly_spending"
    KYC_STATUS = "kyc_status"
    MEAL_LOGS = "meal_logs"
    STEPS_LOGS = "steps_logs"
    SLEEP_LOGS = "sleep_logs"
    WALLETS = "wallets"
