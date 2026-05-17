import re
from typing import Literal

import requests
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field
from requests.exceptions import HTTPError, RequestException
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

mcp = FastMCP("Health-Service")

OPEN_FOOD_FACTS_URL = "https://world.openfoodfacts.org/cgi/search.pl"
THEMEALDB_BASE = "https://www.themealdb.com/api/json/v1/1"
USER_AGENT = "Health-Agent/1.0"
KJ_TO_KCAL = 4.184

session = requests.Session()
session.headers.update({"User-Agent": USER_AGENT})

storage = {"steps": 0}

QUERY_FILLER_PATTERNS = [
    r"^how many calories(?:\s+are)?\s+in\s+",
    r"^calories(?:\s+are)?\s+in\s+",
    r"^calorie(?:\s+count)?\s+(?:for|of|in)\s+",
    r"^what(?:'s| is) the calorie(?:\s+count)? (?:of|for|in)\s+",
    r"^nutrition(?:\s+info)?\s+(?:for|of|in)\s+",
]


class CalorieMatch(BaseModel):
    product_name: str
    kcal_per_100g: float
    confidence: float = Field(ge=0.0, le=1.0)


class CalorieResult(BaseModel):
    food: str
    query_normalized: str
    product_name: str | None = None
    kcal_per_100g: float | None = None
    matches: list[CalorieMatch] = Field(default_factory=list)
    source: str = "open_food_facts"
    status: Literal["ok", "not_found", "no_nutrition", "error"]
    message: str


class RecipeResult(BaseModel):
    ingredient: str
    cuisine: str = ""
    recipes: list[str] = Field(default_factory=list)
    source: str = "themealdb"
    status: Literal["ok", "not_found", "error"]
    message: str


class StepsResult(BaseModel):
    action: str
    steps_total: int
    value: int = 0
    status: Literal["ok", "invalid_input", "error"]
    message: str


def _should_retry_request(exc: BaseException) -> bool:
    if isinstance(exc, (requests.Timeout, requests.ConnectionError)):
        return True
    if isinstance(exc, HTTPError) and exc.response is not None:
        return exc.response.status_code >= 500
    return False


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.5, max=8),
    retry=retry_if_exception(_should_retry_request),
    reraise=True,
)
def _fetch_json(url: str, params: dict | None = None, timeout: float = 15) -> dict:
    response = session.get(url, params=params, timeout=timeout)
    response.raise_for_status()
    return response.json()


def normalize_food_query(food: str) -> str:
    normalized = food.lower().strip()
    for pattern in QUERY_FILLER_PATTERNS:
        normalized = re.sub(pattern, "", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"\s+", " ", normalized).strip(" ?.")
    return normalized or food.lower().strip()


def extract_kcal_per_100g(nutriments: dict) -> float | None:
    kcal = (
        nutriments.get("energy-kcal_100g")
        or nutriments.get("energy-kcal")
        or nutriments.get("energy-kcal_value")
    )
    if kcal is not None:
        return round(float(kcal), 1)

    kj = (
        nutriments.get("energy-kj_100g")
        or nutriments.get("energy-kj")
        or nutriments.get("energy-kj_value")
    )
    if kj is not None:
        return round(float(kj) / KJ_TO_KCAL, 1)

    return None


def score_product_match(query: str, product_name: str, generic_name: str) -> float:
    if not query:
        return 0.0

    best = 0.0
    for raw_name in (product_name, generic_name):
        name = raw_name.lower().strip()
        if not name:
            continue
        if name == query:
            return 1.0
        if query in name:
            best = max(best, 0.85)
        elif name in query:
            best = max(best, 0.65)

        query_tokens = set(query.split())
        name_tokens = set(name.split())
        if query_tokens and name_tokens:
            overlap = len(query_tokens & name_tokens) / len(query_tokens)
            best = max(best, overlap * 0.75)

    return round(best, 3)


def rank_calorie_products(products: list[dict], query: str) -> list[tuple[float, str, float]]:
    ranked: list[tuple[float, str, float]] = []

    for product in products:
        product_name = (product.get("product_name") or "").strip()
        generic_name = (product.get("generic_name") or "").strip()
        display_name = product_name or generic_name
        if not display_name:
            continue

        kcal = extract_kcal_per_100g(product.get("nutriments", {}))
        if kcal is None:
            continue

        confidence = score_product_match(query, product_name, generic_name)
        if confidence <= 0:
            continue

        ranked.append((confidence, display_name, kcal))

    ranked.sort(key=lambda item: (-item[0], item[1]))
    return ranked


@mcp.tool()
def get_calories(food: str) -> CalorieResult:
    """Fetch calorie data from Open Food Facts for a food item or ingredient."""

    raw_food = food.strip()
    if not raw_food:
        return CalorieResult(
            food=food,
            query_normalized="",
            status="error",
            message="Food name cannot be empty.",
        )

    query = normalize_food_query(raw_food)

    try:
        data = _fetch_json(
            OPEN_FOOD_FACTS_URL,
            params={
                "search_terms": query,
                "search_simple": 1,
                "action": "process",
                "json": 1,
                "page_size": 30,
                "fields": "product_name,generic_name,nutriments",
            },
            timeout=15,
        )
        products = data.get("products", [])

        if not products:
            return CalorieResult(
                food=raw_food,
                query_normalized=query,
                status="not_found",
                message=f"No Open Food Facts products found for '{query}'.",
            )

        ranked = rank_calorie_products(products, query)

        if not ranked:
            checked = [
                (p.get("product_name") or p.get("generic_name") or "").strip()
                for p in products[:5]
            ]
            checked = [name for name in checked if name]
            suffix = f" Checked: {', '.join(checked)}." if checked else ""
            return CalorieResult(
                food=raw_food,
                query_normalized=query,
                status="no_nutrition",
                message=(
                    f"Found products for '{query}', but none had usable calorie data."
                    f"{suffix}"
                ),
            )

        top_matches = [
            CalorieMatch(
                product_name=name,
                kcal_per_100g=kcal,
                confidence=confidence,
            )
            for confidence, name, kcal in ranked[:3]
        ]
        best = top_matches[0]

        return CalorieResult(
            food=raw_food,
            query_normalized=query,
            product_name=best.product_name,
            kcal_per_100g=best.kcal_per_100g,
            matches=top_matches,
            status="ok",
            message=(
                f"Best match: {best.product_name} — approximately "
                f"{best.kcal_per_100g} kcal per 100g "
                f"(confidence {best.confidence:.2f})."
            ),
        )

    except RequestException as error:
        return CalorieResult(
            food=raw_food,
            query_normalized=query,
            status="error",
            message=f"Could not fetch calorie data from Open Food Facts: {error}",
        )


@mcp.tool()
def get_recipe(ingredient: str, cuisine: str = "") -> RecipeResult:
    """Fetch recipe ideas from TheMealDB for an ingredient and optional cuisine."""

    ingredient_clean = ingredient.lower().strip()
    cuisine_clean = cuisine.strip()

    if len(ingredient_clean) < 2:
        return RecipeResult(
            ingredient=ingredient,
            cuisine=cuisine_clean,
            status="error",
            message="Ingredient must be at least 2 characters.",
        )

    try:
        ingredient_response = _fetch_json(
            f"{THEMEALDB_BASE}/filter.php",
            params={"i": ingredient_clean},
            timeout=10,
        )
        if ingredient_response.get("meals"):
            recipes = [meal["strMeal"] for meal in ingredient_response["meals"][:3]]
            return RecipeResult(
                ingredient=ingredient_clean,
                cuisine=cuisine_clean,
                recipes=recipes,
                status="ok",
                message=f"Recipe ideas using {ingredient_clean}: {', '.join(recipes)}",
            )

        search_response = _fetch_json(
            f"{THEMEALDB_BASE}/search.php",
            params={"s": ingredient_clean},
            timeout=10,
        )
        if search_response.get("meals"):
            recipes = [meal["strMeal"] for meal in search_response["meals"][:3]]
            return RecipeResult(
                ingredient=ingredient_clean,
                cuisine=cuisine_clean,
                recipes=recipes,
                status="ok",
                message=f"Recipe ideas related to {ingredient_clean}: {', '.join(recipes)}",
            )

        if cuisine_clean:
            cuisine_response = _fetch_json(
                f"{THEMEALDB_BASE}/filter.php",
                params={"a": cuisine_clean},
                timeout=10,
            )
            if cuisine_response.get("meals"):
                recipes = [meal["strMeal"] for meal in cuisine_response["meals"][:3]]
                return RecipeResult(
                    ingredient=ingredient_clean,
                    cuisine=cuisine_clean,
                    recipes=recipes,
                    status="ok",
                    message=(
                        f"No exact {ingredient_clean} recipe; "
                        f"{cuisine_clean} ideas: {', '.join(recipes)}"
                    ),
                )

        return RecipeResult(
            ingredient=ingredient_clean,
            cuisine=cuisine_clean,
            status="not_found",
            message=(
                f"TheMealDB could not find a recipe for {ingredient_clean}. "
                "Try chicken, egg, rice, beef, pasta, salmon, tomato, or cheese."
            ),
        )

    except RequestException as error:
        return RecipeResult(
            ingredient=ingredient_clean,
            cuisine=cuisine_clean,
            status="error",
            message=f"Could not fetch recipe data from TheMealDB: {error}",
        )


@mcp.tool()
def manage_steps(action: str, value: int = 0) -> StepsResult:
    """Manage step count. action can be add, get, or reset."""

    action_clean = action.lower().strip()

    if action_clean == "add":
        if value <= 0:
            return StepsResult(
                action=action_clean,
                steps_total=storage["steps"],
                value=value,
                status="invalid_input",
                message="Please provide a positive number of steps.",
            )

        storage["steps"] += value
        return StepsResult(
            action=action_clean,
            steps_total=storage["steps"],
            value=value,
            status="ok",
            message=f"Added {value} steps. Current total: {storage['steps']} steps.",
        )

    if action_clean == "get":
        return StepsResult(
            action=action_clean,
            steps_total=storage["steps"],
            status="ok",
            message=f"Current step total: {storage['steps']} steps.",
        )

    if action_clean == "reset":
        storage["steps"] = 0
        return StepsResult(
            action=action_clean,
            steps_total=0,
            status="ok",
            message="Step count reset to 0.",
        )

    return StepsResult(
        action=action_clean,
        steps_total=storage["steps"],
        value=value,
        status="invalid_input",
        message="Invalid action. Use add, get, or reset.",
    )


if __name__ == "__main__":
    mcp.run()
