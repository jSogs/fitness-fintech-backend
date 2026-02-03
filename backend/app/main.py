"""FastAPI application entry point."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import get_settings
from .routers import kyc, cards, transactions, rewards, webhooks, meals, steps, sleep, wallet, plaid, simulate, redemptions, profile, notifications

settings = get_settings()

# Create FastAPI app
app = FastAPI(
    title="Fitness Fintech API",
    description="Backend API for fitness rewards-based card issuing platform",
    version="0.1.0",
    docs_url="/docs" if settings.debug else None,
    redoc_url="/redoc" if settings.debug else None,
)

# Configure CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Allow all origins for testing
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(profile.router, prefix="/profile", tags=["Profile"])
app.include_router(notifications.router, prefix="/notifications", tags=["Notifications"])
app.include_router(kyc.router, prefix="/kyc", tags=["KYC"])
app.include_router(cards.router, prefix="/cards", tags=["Cards"])
app.include_router(transactions.router, prefix="/transactions", tags=["Transactions"])
app.include_router(rewards.router, prefix="/rewards", tags=["Rewards"])
app.include_router(meals.router, prefix="/meals", tags=["Meals"])
app.include_router(steps.router, prefix="/steps", tags=["Steps"])
app.include_router(sleep.router, prefix="/sleep", tags=["Sleep"])
app.include_router(wallet.router, prefix="/wallet", tags=["Wallet & Funding"])
app.include_router(plaid.router, prefix="/plaid", tags=["Plaid"])
app.include_router(simulate.router, prefix="/simulate", tags=["Sandbox Simulation"])
app.include_router(redemptions.router, prefix="/redemptions", tags=["Rewards Redemption"])
app.include_router(webhooks.router, prefix="/webhooks", tags=["Webhooks"])


@app.get("/")
async def root():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "app": "Fitness Fintech API",
        "version": "0.1.0"
    }


@app.get("/health")
async def health_check():
    """Detailed health check."""
    return {
        "status": "healthy",
        "environment": settings.app_env,
        "services": {
            "supabase": "configured",
            "lithic": "configured"
        }
    }
