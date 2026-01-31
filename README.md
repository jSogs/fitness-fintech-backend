# Fitness Fintech Backend

A rewards-based card issuing platform backend built with FastAPI and Lithic. Users earn points and cashback for fitness-related spending, healthy meals, and physical activity.

## Features

- **KYC Verification**: Identity verification through Lithic
- **Card Management**: Issue virtual and physical debit cards
- **Transaction Processing**: Webhook-based transaction ingestion from Lithic
- **Rewards Engine**: 
  - Points for gym/fitness spend (3x) and general spend (1x)
  - Cashback for fitness apparel (3%) and supplements (2%)
  - Meal streak rewards with photo verification
  - Steps rewards (future integration with Apple Health/Google Fit)
- **Weekly Spending Minimum**: $100/week spend required to unlock fitness rewards

## Tech Stack

- **Framework**: FastAPI (Python)
- **Database**: Supabase (PostgreSQL)
- **Card Issuing**: Lithic
- **Authentication**: Supabase Auth (JWT)

## Quick Start

### 1. Prerequisites

- Python 3.11+
- Supabase account and project
- Lithic sandbox account

### 2. Installation

```bash
# Clone and enter directory
cd fitness-fintech-backend

# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### 3. Configuration

```bash
# Copy example env file
cp .env.example .env

# Edit .env with your credentials
# - SUPABASE_URL
# - SUPABASE_SERVICE_KEY
# - SUPABASE_JWT_SECRET
# - LITHIC_API_KEY
# - LITHIC_WEBHOOK_SECRET (optional for dev)
```

### 4. Database Setup

Run the migration SQL in your Supabase SQL editor:

```bash
# migrations/001_schema_updates.sql
```

### 5. Run the Server

```bash
# Development
uvicorn backend.app.main:app --reload --port 8000

# Production
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
```

### 6. View API Documentation

Open http://localhost:8000/docs for interactive Swagger UI.

## API Endpoints

### KYC
| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/kyc/submit` | Submit KYC information |
| GET | `/kyc/status` | Check verification status |

### Cards
| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/cards/create` | Create virtual/physical card |
| GET | `/cards` | List user's cards |
| GET | `/cards/{id}` | Get card details |
| PATCH | `/cards/{id}/freeze` | Freeze/unfreeze card |
| DELETE | `/cards/{id}` | Cancel card |

### Transactions
| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/transactions` | List transactions |
| GET | `/transactions/{id}` | Get transaction details |
| GET | `/transactions/summary` | Get spending summary |

### Rewards
| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/rewards/balance` | Get points & cashback balance |
| GET | `/rewards/history` | Get reward earning history |
| GET | `/rewards/weekly-status` | Check weekly spend status |
| GET | `/rewards/breakdown` | Get rewards by category |
| GET | `/rewards/leaderboard` | Get top users |

### Meals
| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/meals/log` | Log meal with photo |
| GET | `/meals/history` | Get meal history |
| GET | `/meals/streak` | Get current streak |
| GET | `/meals/today` | Get today's meals |

### Webhooks
| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/webhooks/lithic` | Receive Lithic events |

## Rewards Rules

### Weekly Minimum Spend
Users must spend **$100 per week** using their card to unlock fitness rewards for that week.

### Points Earning
- **Gym/Fitness spend**: 3 points per $1 (only with weekly minimum)
- **General spend**: 1 point per $1 (always)
- **Healthy meals**: 50 pts base + streak bonus
- **Steps**: 1 pt per 100 steps (daily cap: 100 pts, weekly cap: 500 pts)

### Cashback (Ledger Only)
- **Fitness apparel**: 3% cashback
- **Supplements**: 2% cashback

### Points Value
**1000 points = $5 value**

### Important Rules
- Only **SETTLED** transactions count for rewards
- Refunds subtract rewards from original transaction
- Cashback is tracked separately and not withdrawable in MVP

## Deployment

### Docker

```bash
docker build -t fitness-fintech-backend .
docker run -p 8000:8000 --env-file .env fitness-fintech-backend
```

### Railway / Render

1. Connect your repository
2. Set environment variables
3. Deploy with the provided Dockerfile

### Webhook Setup

After deploying, register your webhook URL in Lithic dashboard:
- URL: `https://your-domain.com/webhooks/lithic`
- Events: `card_transaction.updated`, `account_holder.*`

## Project Structure

```
fitness-fintech-backend/
├── backend/
│   └── app/
│       ├── main.py              # FastAPI app entry
│       ├── config.py            # Environment config
│       ├── database.py          # Supabase client
│       ├── dependencies.py      # Auth middleware
│       ├── models/
│       │   └── schemas.py       # Pydantic models
│       ├── routers/
│       │   ├── kyc.py           # KYC endpoints
│       │   ├── cards.py         # Card endpoints
│       │   ├── transactions.py  # Transaction endpoints
│       │   ├── rewards.py       # Rewards endpoints
│       │   ├── meals.py         # Meal logging endpoints
│       │   └── webhooks.py      # Webhook handler
│       └── services/
│           ├── lithic_service.py    # Lithic SDK wrapper
│           ├── rewards_engine.py    # Rewards calculation
│           └── mcc_classifier.py    # Merchant categorization
├── migrations/
│   └── 001_schema_updates.sql   # Database migrations
├── .cursor/
│   └── mcp.json                 # Lithic MCP config for Cursor
├── requirements.txt
├── Dockerfile
└── README.md
```

## License

MIT
