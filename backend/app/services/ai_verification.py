"""AI-powered verification service for food photos and receipts using OpenAI Vision."""

import base64
import httpx
from typing import Optional, Dict, Any, List
from pydantic import BaseModel
from enum import Enum

from ..config import get_settings


class FoodHealthiness(str, Enum):
    HEALTHY = "healthy"
    MODERATE = "moderate"
    UNHEALTHY = "unhealthy"
    NOT_FOOD = "not_food"
    UNCLEAR = "unclear"


class FoodVerificationResult(BaseModel):
    """Result of AI food photo verification."""
    is_food: bool
    is_healthy: bool
    healthiness: FoodHealthiness
    confidence: float  # 0.0 to 1.0
    detected_items: List[str]
    health_score: int  # 0-100
    reasoning: str
    points_multiplier: float  # 1.0 for healthy, 0.5 for moderate, 0 for unhealthy


class ReceiptVerificationResult(BaseModel):
    """Result of AI receipt verification."""
    is_receipt: bool
    merchant_name: Optional[str]
    total_amount: Optional[float]
    date: Optional[str]
    items: List[Dict[str, Any]]
    is_fitness_related: bool
    fitness_items: List[str]
    is_healthy_food_store: bool = False
    healthy_food_items: List[str] = []
    health_score: int = 0  # 0-100 overall healthiness of purchase
    confidence: float


class AIVerificationService:
    """
    Service for verifying food photos and receipts using OpenAI GPT-4 Vision.
    """
    
    def __init__(self):
        self.settings = get_settings()
        self.api_key = self.settings.openai_api_key
        self.model = "gpt-4o"  # GPT-4 with vision
        self.api_url = "https://api.openai.com/v1/chat/completions"
    
    async def verify_food_photo(
        self,
        image_url: str = None,
        image_base64: str = None,
    ) -> FoodVerificationResult:
        """
        Verify if a photo contains healthy food.
        
        Args:
            image_url: URL of the image (Supabase storage URL)
            image_base64: Base64 encoded image data
            
        Returns:
            FoodVerificationResult with healthiness assessment
        """
        if not self.api_key:
            # Return placeholder result if no API key
            return FoodVerificationResult(
                is_food=True,
                is_healthy=True,
                healthiness=FoodHealthiness.HEALTHY,
                confidence=0.5,
                detected_items=["food (AI verification disabled)"],
                health_score=75,
                reasoning="AI verification is disabled. Please configure OPENAI_API_KEY.",
                points_multiplier=1.0,
            )
        
        # Build the image content
        if image_url:
            image_content = {"type": "image_url", "image_url": {"url": image_url}}
        elif image_base64:
            image_content = {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}
            }
        else:
            raise ValueError("Either image_url or image_base64 must be provided")
        
        prompt = """Analyze this food photo and provide a JSON response with the following fields:

{
  "is_food": true/false,
  "detected_items": ["list", "of", "food", "items"],
  "health_score": 0-100,
  "healthiness": "healthy" | "moderate" | "unhealthy" | "not_food" | "unclear",
  "reasoning": "Brief explanation of the health assessment"
}

Health scoring guidelines:
- 80-100 (healthy): Vegetables, fruits, lean proteins, whole grains, salads, grilled fish/chicken
- 50-79 (moderate): Mixed meals with some healthy components, moderate portions
- 0-49 (unhealthy): Fast food, deep fried items, sugary drinks, excessive carbs, processed foods

Be strict but fair. A balanced home-cooked meal with vegetables and protein should score well.
If the image is not food, set is_food to false and healthiness to "not_food".

Respond ONLY with valid JSON, no other text."""

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(
                    self.api_url,
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": prompt},
                                    image_content,
                                ],
                            }
                        ],
                        "max_tokens": 500,
                    },
                )
                
                if response.status_code != 200:
                    print(f"[AI] OpenAI API error: {response.status_code} - {response.text}")
                    return self._fallback_result("API error")
                
                data = response.json()
                content = data["choices"][0]["message"]["content"]
                
                # Parse the JSON response
                import json
                # Clean up the response (remove markdown code blocks if present)
                content = content.strip()
                if content.startswith("```"):
                    content = content.split("```")[1]
                    if content.startswith("json"):
                        content = content[4:]
                content = content.strip()
                
                result = json.loads(content)
                
                is_food = result.get("is_food", False)
                health_score = result.get("health_score", 50)
                healthiness_str = result.get("healthiness", "unclear")
                
                # Map healthiness to enum
                try:
                    healthiness = FoodHealthiness(healthiness_str)
                except ValueError:
                    healthiness = FoodHealthiness.UNCLEAR
                
                # Determine if healthy (score >= 60)
                is_healthy = health_score >= 60 and is_food
                
                # Calculate points multiplier
                if not is_food:
                    points_multiplier = 0.0
                elif health_score >= 80:
                    points_multiplier = 1.0
                elif health_score >= 60:
                    points_multiplier = 0.75
                elif health_score >= 40:
                    points_multiplier = 0.5
                else:
                    points_multiplier = 0.0
                
                return FoodVerificationResult(
                    is_food=is_food,
                    is_healthy=is_healthy,
                    healthiness=healthiness,
                    confidence=0.9,  # High confidence from GPT-4V
                    detected_items=result.get("detected_items", []),
                    health_score=health_score,
                    reasoning=result.get("reasoning", ""),
                    points_multiplier=points_multiplier,
                )
                
        except Exception as e:
            print(f"[AI] Error verifying food photo: {e}")
            return self._fallback_result(str(e))
    
    async def verify_receipt(
        self,
        image_url: str = None,
        image_base64: str = None,
    ) -> ReceiptVerificationResult:
        """
        Verify and extract information from a receipt photo.
        
        Args:
            image_url: URL of the receipt image
            image_base64: Base64 encoded image data
            
        Returns:
            ReceiptVerificationResult with extracted receipt data
        """
        if not self.api_key:
            return ReceiptVerificationResult(
                is_receipt=False,
                merchant_name=None,
                total_amount=None,
                date=None,
                items=[],
                is_fitness_related=False,
                fitness_items=[],
                confidence=0.5,
            )
        
        # Build the image content
        if image_url:
            image_content = {"type": "image_url", "image_url": {"url": image_url}}
        elif image_base64:
            image_content = {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}
            }
        else:
            raise ValueError("Either image_url or image_base64 must be provided")
        
        prompt = """Analyze this receipt image and provide a JSON response:

{
  "is_receipt": true/false,
  "merchant_name": "Store name or null",
  "total_amount": 123.45 or null,
  "date": "YYYY-MM-DD or null",
  "items": [
    {"name": "Item name", "price": 12.99, "quantity": 1, "is_healthy": true/false}
  ],
  "is_fitness_related": true/false,
  "fitness_items": ["list of fitness-related items"],
  "is_healthy_food_store": true/false,
  "healthy_food_items": ["list of healthy food items"],
  "health_score": 0-100
}

HEALTHY FOOD STORES (is_healthy_food_store = true):
- Whole Foods, Trader Joe's, Sprouts, Natural Grocers
- Erewhon, Earth Fare, Fresh Thyme, The Fresh Market
- Any organic/natural food store

FITNESS-RELATED items include:
- Gym memberships, fitness classes, sports equipment
- Protein powder, supplements, vitamins, creatine
- Athletic apparel, workout gear

HEALTHY FOOD ITEMS (add to healthy_food_items):
- Diet/zero-sugar drinks (Diet Coke, Coke Zero, Zevia, etc.)
- Low-carb/keto products, sugar-free items
- Organic produce, vegetables, fruits
- Lean proteins (chicken breast, fish, turkey)
- Whole grains, quinoa, brown rice
- Greek yogurt, cottage cheese
- Nuts, seeds, healthy snacks
- Protein bars, low-calorie snacks
- Sparkling water, unsweetened beverages
- Salads, pre-made healthy meals

HEALTH SCORE guidelines:
- 80-100: Mostly healthy items, health food store, organic
- 50-79: Mix of healthy and regular items
- 0-49: Mostly processed/unhealthy items

Respond ONLY with valid JSON, no other text."""

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(
                    self.api_url,
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": prompt},
                                    image_content,
                                ],
                            }
                        ],
                        "max_tokens": 1000,
                    },
                )
                
                if response.status_code != 200:
                    print(f"[AI] OpenAI API error: {response.status_code}")
                    return self._fallback_receipt_result()
                
                data = response.json()
                content = data["choices"][0]["message"]["content"]
                
                # Parse JSON
                import json
                content = content.strip()
                if content.startswith("```"):
                    content = content.split("```")[1]
                    if content.startswith("json"):
                        content = content[4:]
                content = content.strip()
                
                result = json.loads(content)
                
                return ReceiptVerificationResult(
                    is_receipt=result.get("is_receipt", False),
                    merchant_name=result.get("merchant_name"),
                    total_amount=result.get("total_amount"),
                    date=result.get("date"),
                    items=result.get("items", []),
                    is_fitness_related=result.get("is_fitness_related", False),
                    fitness_items=result.get("fitness_items", []),
                    is_healthy_food_store=result.get("is_healthy_food_store", False),
                    healthy_food_items=result.get("healthy_food_items", []),
                    health_score=result.get("health_score", 0),
                    confidence=0.85,
                )
                
        except Exception as e:
            print(f"[AI] Error verifying receipt: {e}")
            return self._fallback_receipt_result()
    
    def _fallback_result(self, error: str) -> FoodVerificationResult:
        """Return a fallback result when AI verification fails."""
        return FoodVerificationResult(
            is_food=True,
            is_healthy=True,
            healthiness=FoodHealthiness.MODERATE,
            confidence=0.3,
            detected_items=["unknown (verification failed)"],
            health_score=50,
            reasoning=f"AI verification failed: {error}. Defaulting to moderate.",
            points_multiplier=0.5,
        )
    
    def _fallback_receipt_result(self) -> ReceiptVerificationResult:
        """Return a fallback result when receipt verification fails."""
        return ReceiptVerificationResult(
            is_receipt=False,
            merchant_name=None,
            total_amount=None,
            date=None,
            items=[],
            is_fitness_related=False,
            fitness_items=[],
            is_healthy_food_store=False,
            healthy_food_items=[],
            health_score=0,
            confidence=0.0,
        )


# Singleton instance
_ai_service: Optional[AIVerificationService] = None


def get_ai_verification_service() -> AIVerificationService:
    """Get the AI verification service singleton."""
    global _ai_service
    if _ai_service is None:
        _ai_service = AIVerificationService()
    return _ai_service
