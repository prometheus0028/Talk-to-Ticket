"""Authentication and user profile schemas."""

from __future__ import annotations

from pydantic import BaseModel, Field


class RegisterRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    display_name: str = Field(min_length=2, max_length=200)
    password: str = Field(min_length=8, max_length=128)
    workspace_name: str = Field(default="My Workspace", min_length=2, max_length=200)


class LoginRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class UserResponse(BaseModel):
    id: str
    tenant_id: str
    email: str
    display_name: str
    role: str
    is_demo: bool
    authorized_project_keys: list[str] = Field(default_factory=list)


class SessionResponse(BaseModel):
    user: UserResponse
    csrf_token: str
