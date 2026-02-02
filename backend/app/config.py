"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pydantic_settings import BaseSettings
from decimal import Decimal


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""
    
    # Supabase
    supabase_url: str
    supabase_service_key: str
    supabase_jwt_secret: str
    
    # Lithic
    lithic_api_key: str
    lithic_webhook_secret: str = ""
    lithic_api_base_url: str = "https://sandbox.lithic.com/v1"
    
    # App
    app_env: str = "development"
    debug: bool = True
    
    # OpenAI (for food/receipt verification)
    openai_api_key: str = ""
    
    # Plaid (for bank account linking)
    plaid_client_id: str = ""
    plaid_secret: str = ""
    plaid_environment: str = "sandbox"  # sandbox, development, or production
    
    # Rewards Configuration
    weekly_spend_minimum: Decimal = Decimal("100.00")
    points_per_dollar_gym: int = 3
    points_per_dollar_general: int = 1
    cashback_percent_apparel: Decimal = Decimal("0.03")
    cashback_percent_supplements: Decimal = Decimal("0.02")
    daily_steps_points_cap: int = 100
    weekly_steps_points_cap: int = 500
    meal_points_base: int = 50
    
    # Cron/Scheduled Jobs
    cron_secret: str = "change-me-in-production"
    
    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"


@lru_cache()
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
