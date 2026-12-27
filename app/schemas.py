"""Pydantic schemas for REST API requests and MCP tool contracts."""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


DietType = Literal["veg", "jain", "eggetarian", "nonveg"]


# ---------------------------------------------------------------------------
# Auth & Eval Token Contract
# ---------------------------------------------------------------------------
class EvalTokenRequest(BaseModel):
    diet: str = Field(default="nonveg", description="veg | jain | eggetarian | nonveg")
    allergens: list[str] = Field(default_factory=list, description="Allergens to block (e.g. peanut, dairy, shellfish)")
    city: str = Field(default="Bengaluru", description="City: Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune")
    budget: int = Field(default=500, ge=0, description="Default order budget in INR")
    address: str | None = Field(default=None, description="Optional delivery address override for this fresh user")
    name: str | None = Field(default=None, description="Optional display name")


class EvalTokenResponse(BaseModel):
    token: str
    user_id: str
    profile: dict[str, Any]


class SignupRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=3, max_length=120)
    password: str = Field(min_length=6, max_length=128)
    city: str = "Bengaluru"
    address: str | None = None
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    default_budget: int = Field(default=500, ge=50, le=50000)


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    city: str | None = None
    address: str | None = Field(default=None, min_length=3, max_length=250)
    lat: float | None = None
    lng: float | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    default_budget: int | None = Field(default=None, ge=50, le=50000)


# ---------------------------------------------------------------------------
# Cart & Orders
# ---------------------------------------------------------------------------
class AddToCartRequest(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=50)


class UpdateCartItemRequest(BaseModel):
    quantity: int = Field(ge=0, le=50)


class PlaceOrderRequest(BaseModel):
    confirmation_id: str = Field(min_length=4)
    confirm_high_value: bool = False
    confirmed_amount: int | None = None


class CancelOrderRequest(BaseModel):
    reason: str = "Cancelled by user"


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None


class GroupCreateRequest(BaseModel):
    title: str = Field(default="Team Lunch Order", min_length=2, max_length=100)
    city: str | None = None
    restaurant_id: str | None = None


class GroupAddItemRequest(BaseModel):
    member_name: str = Field(min_length=1, max_length=60)
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=20)
    note: str = Field(default="", max_length=160)
