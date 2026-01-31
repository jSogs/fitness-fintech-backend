"""Merchant Category Code (MCC) classifier for fitness-related transactions."""

from enum import Enum
from typing import Optional, Tuple
from dataclasses import dataclass


class SpendCategory(str, Enum):
    """Categories for reward calculation."""
    GYM_FITNESS = "gym_fitness"
    FITNESS_APPAREL = "fitness_apparel"
    SUPPLEMENTS = "supplements"
    SPORTING_GOODS = "sporting_goods"
    HEALTHY_FOOD = "healthy_food"
    GENERAL = "general"


@dataclass
class MCCClassification:
    """Result of MCC classification."""
    category: SpendCategory
    is_fitness_related: bool
    bonus_eligible: bool
    cashback_eligible: bool
    cashback_rate: float = 0.0


class MCCClassifier:
    """
    Classifier for merchant category codes to determine rewards eligibility.
    
    MCC Reference:
    - 7941: Sports Clubs, Gyms
    - 7999: Recreation Services (fitness centers)
    - 7997: Country Clubs, Membership Clubs
    - 5655: Sports & Riding Apparel Stores
    - 5941: Sporting Goods Stores
    - 5499: Misc Food Stores (supplements)
    - 5812: Eating Places, Restaurants
    - 5814: Fast Food Restaurants
    - 5411: Grocery Stores, Supermarkets
    """
    
    # MCCs for gym/fitness (3x points)
    GYM_FITNESS_MCCS = {
        "7941",  # Sports Clubs, Gyms
        "7999",  # Recreation Services
        "7997",  # Country Clubs, Membership Clubs (some fitness facilities)
        "7032",  # Sporting and Recreational Camps
        "7941",  # Athletic Fields, Commercial Sports
    }
    
    # MCCs for fitness apparel (3% cashback)
    FITNESS_APPAREL_MCCS = {
        "5655",  # Sports & Riding Apparel Stores
        "5699",  # Misc Apparel & Accessory Shops
    }
    
    # MCCs for sporting goods
    SPORTING_GOODS_MCCS = {
        "5941",  # Sporting Goods Stores
    }
    
    # MCCs where supplements might be sold (need keyword matching)
    POTENTIAL_SUPPLEMENT_MCCS = {
        "5499",  # Misc Food Stores
        "5912",  # Drug Stores, Pharmacies
        "5411",  # Grocery Stores (some sell supplements)
    }
    
    # Keywords indicating supplement purchases
    SUPPLEMENT_KEYWORDS = {
        "gnc", "vitamin", "supplement", "protein", "nutrition",
        "whey", "creatine", "bcaa", "pre-workout", "preworkout",
        "amino", "collagen", "omega", "fish oil", "bodybuilding",
        "muscle", "fitness nutrition", "health store"
    }
    
    # Fitness apparel brand keywords
    FITNESS_APPAREL_KEYWORDS = {
        "nike", "adidas", "under armour", "lululemon", "athleta",
        "gym shark", "gymshark", "reebok", "puma sport", "fabletics",
        "alo yoga", "outdoor voices", "beyond yoga", "sweaty betty"
    }
    
    def classify(
        self,
        mcc: str,
        merchant_name: Optional[str] = None,
        merchant_descriptor: Optional[str] = None,
    ) -> MCCClassification:
        """
        Classify a transaction based on MCC and merchant info.
        
        Args:
            mcc: Merchant category code
            merchant_name: Merchant name (optional)
            merchant_descriptor: Merchant descriptor from card network (optional)
            
        Returns:
            MCCClassification with category and eligibility info
        """
        mcc = str(mcc).strip()
        
        # Combine merchant info for keyword matching
        merchant_text = ""
        if merchant_name:
            merchant_text += merchant_name.lower()
        if merchant_descriptor:
            merchant_text += " " + merchant_descriptor.lower()
        
        # Check gym/fitness MCCs first (highest priority)
        if mcc in self.GYM_FITNESS_MCCS:
            return MCCClassification(
                category=SpendCategory.GYM_FITNESS,
                is_fitness_related=True,
                bonus_eligible=True,
                cashback_eligible=False,
            )
        
        # Check fitness apparel
        if mcc in self.FITNESS_APPAREL_MCCS or self._matches_keywords(merchant_text, self.FITNESS_APPAREL_KEYWORDS):
            return MCCClassification(
                category=SpendCategory.FITNESS_APPAREL,
                is_fitness_related=True,
                bonus_eligible=True,
                cashback_eligible=True,
                cashback_rate=0.03,  # 3% cashback
            )
        
        # Check supplements (MCC + keyword matching)
        if mcc in self.POTENTIAL_SUPPLEMENT_MCCS and self._matches_keywords(merchant_text, self.SUPPLEMENT_KEYWORDS):
            return MCCClassification(
                category=SpendCategory.SUPPLEMENTS,
                is_fitness_related=True,
                bonus_eligible=True,
                cashback_eligible=True,
                cashback_rate=0.02,  # 2% cashback
            )
        
        # Check sporting goods
        if mcc in self.SPORTING_GOODS_MCCS:
            return MCCClassification(
                category=SpendCategory.SPORTING_GOODS,
                is_fitness_related=True,
                bonus_eligible=True,
                cashback_eligible=False,
            )
        
        # Default: general spend
        return MCCClassification(
            category=SpendCategory.GENERAL,
            is_fitness_related=False,
            bonus_eligible=False,
            cashback_eligible=False,
        )
    
    def _matches_keywords(self, text: str, keywords: set) -> bool:
        """Check if text contains any of the keywords."""
        if not text:
            return False
        text_lower = text.lower()
        return any(keyword in text_lower for keyword in keywords)
    
    def get_points_multiplier(self, classification: MCCClassification) -> int:
        """
        Get points multiplier based on classification.
        
        Returns:
            Points multiplier (e.g., 3 for gym, 1 for general)
        """
        if classification.category == SpendCategory.GYM_FITNESS:
            return 3  # 3x points for gym/fitness
        elif classification.is_fitness_related:
            return 2  # 2x points for other fitness-related
        else:
            return 1  # 1x points for general
    
    def get_reward_type(self, classification: MCCClassification) -> str:
        """Get reward type string for database storage."""
        category_to_reward = {
            SpendCategory.GYM_FITNESS: "gym_spend",
            SpendCategory.FITNESS_APPAREL: "fitness_apparel",
            SpendCategory.SUPPLEMENTS: "supplements",
            SpendCategory.SPORTING_GOODS: "gym_spend",  # Group with gym
            SpendCategory.HEALTHY_FOOD: "meal_streak",
            SpendCategory.GENERAL: "general_spend",
        }
        return category_to_reward.get(classification.category, "general_spend")


# Singleton instance
_classifier = None

def get_mcc_classifier() -> MCCClassifier:
    """Get MCC classifier instance."""
    global _classifier
    if _classifier is None:
        _classifier = MCCClassifier()
    return _classifier
