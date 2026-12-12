"""Shared constants and paths."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CATEGORIES = [
    "Groceries",
    "Dining & Coffee",
    "Bars & Alcohol",
    "Transportation & Fuel",
    "Travel",
    "Housing & Rent",
    "Utilities & Phone",
    "Insurance",
    "Health & Fitness",
    "Personal Care",
    "Shopping",
    "Home & Garden",
    "Electronics & Software",
    "Subscriptions & Streaming",
    "Entertainment",
    "Education",
    "Childcare",
    "Gifts & Charity",
    "Pets",
    "Cash & ATM",
    "Fees & Interest",
    "Taxes",
    "Other",
    "Needs review",
    # Not counted as spending
    "Income",
    "Transfers",
    "Investments",
]
NON_SPENDING = {"Income", "Transfers", "Investments"}
FIXED = {"Housing & Rent", "Utilities & Phone", "Insurance", "Taxes", "Fees & Interest", "Childcare"}
ESSENTIAL = {"Groceries", "Transportation & Fuel", "Health & Fitness"}


def tier(category: str) -> str:
    if category in FIXED:
        return "fixed"
    if category in ESSENTIAL:
        return "essential"
    return "unclassified" if category in {"Other", "Needs review"} else "discretionary"


REVIEW = "Needs review"  # spending we could not classify with certainty; shown in its own report section

# Used only when the LLM is unavailable.
TELLER_CATEGORY_FALLBACK = {
    "accommodation": "Travel",
    "advertising": "Other",
    "bar": "Bars & Alcohol",
    "charity": "Gifts & Charity",
    "clothing": "Shopping",
    "dining": "Dining & Coffee",
    "education": "Education",
    "electronics": "Electronics & Software",
    "entertainment": "Entertainment",
    "fuel": "Transportation & Fuel",
    "general": "Other",
    "groceries": "Groceries",
    "health": "Health & Fitness",
    "home": "Home & Garden",
    "income": "Income",
    "insurance": "Insurance",
    "investment": "Investments",
    "loan": "Housing & Rent",
    "office": "Other",
    "phone": "Utilities & Phone",
    "service": "Other",
    "shopping": "Shopping",
    "software": "Electronics & Software",
    "sport": "Health & Fitness",
    "tax": "Taxes",
    "transport": "Transportation & Fuel",
    "transportation": "Transportation & Fuel",
    "utilities": "Utilities & Phone",
}

# Plaid personal_finance_category.primary (lowercased) -> our categories; fallback only.
TELLER_CATEGORY_FALLBACK.update({
    "income": "Income",
    "transfer_in": "Transfers",
    "transfer_out": "Transfers",
    "loan_payments": "Transfers",
    "bank_fees": "Fees & Interest",
    "entertainment": "Entertainment",
    "food_and_drink": "Dining & Coffee",
    "general_merchandise": "Shopping",
    "general_services": "Other",
    "government_and_non_profit": "Gifts & Charity",
    "home_improvement": "Home & Garden",
    "medical": "Health & Fitness",
    "personal_care": "Personal Care",
    "rent_and_utilities": "Utilities & Phone",
    "transportation": "Transportation & Fuel",
    "travel": "Travel",
})

# Plaid detailed categories (lowercased) checked before the primary-level mapping above.
PLAID_DETAILED = {
    "food_and_drink_groceries": "Groceries",
    "food_and_drink_beer_wine_and_liquor": "Bars & Alcohol",
    "food_and_drink_vending_machines": "Dining & Coffee",
    "rent_and_utilities_rent": "Housing & Rent",
    "rent_and_utilities_telephone": "Utilities & Phone",
    "rent_and_utilities_internet_and_cable": "Utilities & Phone",
    "entertainment_tv_and_movies": "Subscriptions & Streaming",
    "entertainment_music_and_audio": "Subscriptions & Streaming",
    "general_merchandise_electronics": "Electronics & Software",
    "general_merchandise_pet_supplies": "Pets",
    "general_merchandise_gifts_and_novelties": "Gifts & Charity",
    "general_services_insurance": "Insurance",
    "general_services_education": "Education",
    "general_services_automotive": "Transportation & Fuel",
    "general_services_storage": "Home & Garden",
    "medical_pharmacies_and_supplements": "Health & Fitness",
    "personal_care_gyms_and_fitness_centers": "Health & Fitness",
    "personal_care_hair_and_beauty": "Personal Care",
    "personal_care_laundry_and_dry_cleaning": "Personal Care",
    "transportation_gas": "Transportation & Fuel",
    "travel_lodging": "Travel",
    "travel_flights": "Travel",
    "government_and_non_profit_tax_payment": "Taxes",
    "government_and_non_profit_donations": "Gifts & Charity",
    "transfer_out_investment_and_retirement_funds": "Investments",
    "transfer_in_investment_and_retirement_funds": "Investments",
}
PLAID_PRIMARIES = (
    "income", "transfer_in", "transfer_out", "loan_payments", "bank_fees", "entertainment", "food_and_drink",
    "general_merchandise", "general_services", "government_and_non_profit", "home_improvement", "medical",
    "personal_care", "rent_and_utilities", "transportation", "travel",
)


def fallback_category(hint: str | None) -> str:
    h = (hint or "").lower()
    if h in PLAID_DETAILED:
        return PLAID_DETAILED[h]
    if h in TELLER_CATEGORY_FALLBACK:
        return TELLER_CATEGORY_FALLBACK[h]
    for p in PLAID_PRIMARIES:
        if h.startswith(p + "_"):
            return TELLER_CATEGORY_FALLBACK[p]
    return "Other"


MODEL = os.environ.get("MODEL", "openai/gpt-4.1-mini")


def data_dir() -> Path:
    return Path(os.environ.get("TRACKER_DATA_DIR", ROOT / "data"))


def reports_dir() -> Path:
    return Path(os.environ.get("TRACKER_REPORTS_DIR", ROOT / "reports"))


def out_dir() -> Path:
    return Path(os.environ.get("TRACKER_OUT_DIR", ROOT / "out"))
