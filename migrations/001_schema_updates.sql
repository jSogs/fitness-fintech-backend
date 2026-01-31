-- Migration: Schema updates for Fitness Fintech Backend
-- Run this in your Supabase SQL editor

-- ============================================
-- 1. Modify existing 'cards' table
-- ============================================
ALTER TABLE public.cards
ADD COLUMN IF NOT EXISTS lithic_card_token TEXT UNIQUE,
ADD COLUMN IF NOT EXISTS lithic_account_token TEXT,
ADD COLUMN IF NOT EXISTS last_four TEXT;

-- Remove the old card_number column if you want (it will come from Lithic)
-- ALTER TABLE public.cards DROP COLUMN IF EXISTS card_number;

-- Update the card_number to be nullable since Lithic manages card details
ALTER TABLE public.cards ALTER COLUMN card_number DROP NOT NULL;

-- ============================================
-- 2. Modify existing 'transactions' table
-- ============================================
ALTER TABLE public.transactions
ADD COLUMN IF NOT EXISTS lithic_token TEXT UNIQUE,
ADD COLUMN IF NOT EXISTS mcc TEXT,
ADD COLUMN IF NOT EXISTS status TEXT DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SETTLED', 'DECLINED', 'VOIDED', 'REFUND')),
ADD COLUMN IF NOT EXISTS settled_amount NUMERIC,
ADD COLUMN IF NOT EXISTS merchant_mcc TEXT,
ADD COLUMN IF NOT EXISTS original_transaction_id UUID REFERENCES public.transactions(id);

-- Create index for faster lookups
CREATE INDEX IF NOT EXISTS idx_transactions_lithic_token ON public.transactions(lithic_token);
CREATE INDEX IF NOT EXISTS idx_transactions_status ON public.transactions(status);
CREATE INDEX IF NOT EXISTS idx_transactions_user_created ON public.transactions(user_id, created_at DESC);

-- ============================================
-- 3. Modify existing 'rewards' table - expand types
-- ============================================
-- Drop the old constraint and add new one with expanded types
ALTER TABLE public.rewards DROP CONSTRAINT IF EXISTS rewards_type_check;
ALTER TABLE public.rewards ADD CONSTRAINT rewards_type_check 
  CHECK (type IN ('cashback', 'photo_bonus', 'signup', 'referral', 'gym_spend', 'steps', 'meal_streak', 'fitness_apparel', 'supplements', 'general_spend'));

-- ============================================
-- 4. Create 'cashback_balances' table
-- ============================================
CREATE TABLE IF NOT EXISTS public.cashback_balances (
  id UUID NOT NULL DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL UNIQUE,
  total_cashback NUMERIC NOT NULL DEFAULT 0.00,
  lifetime_cashback NUMERIC NOT NULL DEFAULT 0.00,
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  CONSTRAINT cashback_balances_pkey PRIMARY KEY (id),
  CONSTRAINT cashback_balances_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE
);

-- Enable RLS
ALTER TABLE public.cashback_balances ENABLE ROW LEVEL SECURITY;

-- RLS policies
CREATE POLICY "Users can view own cashback balance" ON public.cashback_balances
  FOR SELECT USING (auth.uid() = user_id);

-- ============================================
-- 5. Create 'weekly_spending' table
-- ============================================
CREATE TABLE IF NOT EXISTS public.weekly_spending (
  id UUID NOT NULL DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL,
  week_start DATE NOT NULL,
  week_end DATE NOT NULL,
  total_spent NUMERIC NOT NULL DEFAULT 0.00,
  rewards_unlocked BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  CONSTRAINT weekly_spending_pkey PRIMARY KEY (id),
  CONSTRAINT weekly_spending_user_week_unique UNIQUE (user_id, week_start),
  CONSTRAINT weekly_spending_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE
);

-- Enable RLS
ALTER TABLE public.weekly_spending ENABLE ROW LEVEL SECURITY;

-- RLS policies
CREATE POLICY "Users can view own weekly spending" ON public.weekly_spending
  FOR SELECT USING (auth.uid() = user_id);

-- Create index for faster lookups
CREATE INDEX IF NOT EXISTS idx_weekly_spending_user_week ON public.weekly_spending(user_id, week_start DESC);

-- ============================================
-- 6. Create 'kyc_status' table
-- ============================================
CREATE TABLE IF NOT EXISTS public.kyc_status (
  id UUID NOT NULL DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL UNIQUE,
  lithic_account_holder_token TEXT UNIQUE,
  status TEXT NOT NULL DEFAULT 'NOT_SUBMITTED' CHECK (status IN ('NOT_SUBMITTED', 'PENDING', 'PENDING_DOCUMENT', 'PENDING_RESUBMIT', 'ACCEPTED', 'REJECTED')),
  status_reasons JSONB,
  submitted_at TIMESTAMP WITH TIME ZONE,
  verified_at TIMESTAMP WITH TIME ZONE,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  CONSTRAINT kyc_status_pkey PRIMARY KEY (id),
  CONSTRAINT kyc_status_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE
);

-- Enable RLS
ALTER TABLE public.kyc_status ENABLE ROW LEVEL SECURITY;

-- RLS policies
CREATE POLICY "Users can view own KYC status" ON public.kyc_status
  FOR SELECT USING (auth.uid() = user_id);

-- ============================================
-- 7. Create 'meal_logs' table
-- ============================================
CREATE TABLE IF NOT EXISTS public.meal_logs (
  id UUID NOT NULL DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL,
  photo_url TEXT NOT NULL,
  verified BOOLEAN DEFAULT false,
  verification_result JSONB,
  meal_type TEXT CHECK (meal_type IN ('breakfast', 'lunch', 'dinner', 'snack')),
  is_healthy BOOLEAN,
  streak_day INTEGER DEFAULT 0,
  points_awarded INTEGER DEFAULT 0,
  logged_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  verified_at TIMESTAMP WITH TIME ZONE,
  CONSTRAINT meal_logs_pkey PRIMARY KEY (id),
  CONSTRAINT meal_logs_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE
);

-- Enable RLS
ALTER TABLE public.meal_logs ENABLE ROW LEVEL SECURITY;

-- RLS policies
CREATE POLICY "Users can view own meal logs" ON public.meal_logs
  FOR SELECT USING (auth.uid() = user_id);

CREATE POLICY "Users can insert own meal logs" ON public.meal_logs
  FOR INSERT WITH CHECK (auth.uid() = user_id);

-- Create index
CREATE INDEX IF NOT EXISTS idx_meal_logs_user_date ON public.meal_logs(user_id, logged_at DESC);

-- ============================================
-- 8. Create 'steps_logs' table (for future steps tracking)
-- ============================================
CREATE TABLE IF NOT EXISTS public.steps_logs (
  id UUID NOT NULL DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL,
  date DATE NOT NULL,
  steps INTEGER NOT NULL DEFAULT 0,
  source TEXT DEFAULT 'manual' CHECK (source IN ('manual', 'apple_health', 'google_fit', 'fitbit', 'garmin')),
  points_awarded INTEGER DEFAULT 0,
  synced_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  CONSTRAINT steps_logs_pkey PRIMARY KEY (id),
  CONSTRAINT steps_logs_user_date_unique UNIQUE (user_id, date),
  CONSTRAINT steps_logs_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE
);

-- Enable RLS
ALTER TABLE public.steps_logs ENABLE ROW LEVEL SECURITY;

-- RLS policies
CREATE POLICY "Users can view own steps logs" ON public.steps_logs
  FOR SELECT USING (auth.uid() = user_id);

CREATE POLICY "Users can insert own steps logs" ON public.steps_logs
  FOR INSERT WITH CHECK (auth.uid() = user_id);

-- ============================================
-- 9. Create function to auto-update 'updated_at' timestamps
-- ============================================
CREATE OR REPLACE FUNCTION public.update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Apply triggers
DROP TRIGGER IF EXISTS update_cashback_balances_updated_at ON public.cashback_balances;
CREATE TRIGGER update_cashback_balances_updated_at
  BEFORE UPDATE ON public.cashback_balances
  FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();

DROP TRIGGER IF EXISTS update_weekly_spending_updated_at ON public.weekly_spending;
CREATE TRIGGER update_weekly_spending_updated_at
  BEFORE UPDATE ON public.weekly_spending
  FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();

DROP TRIGGER IF EXISTS update_kyc_status_updated_at ON public.kyc_status;
CREATE TRIGGER update_kyc_status_updated_at
  BEFORE UPDATE ON public.kyc_status
  FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();

-- ============================================
-- 10. Create helper function for week boundaries
-- ============================================
CREATE OR REPLACE FUNCTION public.get_week_boundaries(target_date DATE DEFAULT CURRENT_DATE)
RETURNS TABLE (week_start DATE, week_end DATE) AS $$
BEGIN
  -- Week starts on Monday
  RETURN QUERY SELECT 
    (target_date - EXTRACT(ISODOW FROM target_date)::INTEGER + 1)::DATE as week_start,
    (target_date - EXTRACT(ISODOW FROM target_date)::INTEGER + 7)::DATE as week_end;
END;
$$ LANGUAGE plpgsql;
