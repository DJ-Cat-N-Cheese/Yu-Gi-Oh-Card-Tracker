"""Request and response models of the session routes. No route repeats a password in an answer."""

from typing import Optional

from pydantic import BaseModel, Field

from src.api.models_live import LivePosition
from src.services.auth_service import MAX_PASSWORD_LENGTH, MAX_USERNAME_LENGTH


class SignInRequest(BaseModel):
    username: str = Field(..., max_length=4 * MAX_USERNAME_LENGTH)
    password: str = Field(..., max_length=8 * MAX_PASSWORD_LENGTH)


class SessionState(BaseModel):
    signed_in: bool
    username: Optional[str] = None
    user_id: Optional[str] = Field(None, description="Immutable id of the signed-in account")
    display_name: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = Field(None, description="admin or user")
    registration: Optional[str] = Field(None, description="Signed out: invite (accounts by invitation only) or open")
    default_password: bool = Field(False, description="The password is still the one of a new installation")
    live: Optional[LivePosition] = Field(None, description="Where to read on in the live channel")


class DeviceSession(BaseModel):
    id: str
    device: str = Field(..., description="Browser and system, e.g. `Safari on iPhone`")
    created_at: str
    last_used_at: str
    current: bool = Field(..., description="The session of this request")


class SessionsEnded(BaseModel):
    ended: int


class AccountChangeRequest(BaseModel):
    current_password: str = Field(..., max_length=8 * MAX_PASSWORD_LENGTH)
    username: str = Field(..., max_length=4 * MAX_USERNAME_LENGTH)
    new_password: Optional[str] = Field(None, max_length=8 * MAX_PASSWORD_LENGTH,
                                        description="Leave out to keep the password")
