"""FastAPI application entry point."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import get_settings
from .routers import kyc, cards, transactions, rewards, webhooks, meals, steps, wallet, plaid, simulate, redemptions, profile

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
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:5173",  # Vite dev server
        "http://localhost:5174",  # Vite alternate port
        "http://localhost:8080",
        "http://localhost:19006",  # Expo web
        "https://*.lovable.app",
        # Add your production domains here
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "Origin", "X-Requested-With"],
    expose_headers=["*"],
)

# Include routers
app.include_router(profile.router, prefix="/profile", tags=["Profile"])
app.include_router(kyc.router, prefix="/kyc", tags=["KYC"])
app.include_router(cards.router, prefix="/cards", tags=["Cards"])
app.include_router(transactions.router, prefix="/transactions", tags=["Transactions"])
app.include_router(rewards.router, prefix="/rewards", tags=["Rewards"])
app.include_router(meals.router, prefix="/meals", tags=["Meals"])
app.include_router(steps.router, prefix="/steps", tags=["Steps"])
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
