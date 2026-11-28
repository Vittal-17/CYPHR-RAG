"""Public FastAPI request models."""

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fullname: str = Field(..., min_length=1, max_length=120)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=1024)
    include_bearer_fallback: bool = False

    @field_validator("fullname")
    @classmethod
    def _validate_fullname(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Full name must not be empty")
        return stripped

class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(..., min_length=1, max_length=1024)
    include_bearer_fallback: bool = False

class GoogleAuthRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credential: str = Field(..., min_length=1, max_length=8192)

class CreateKBRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Knowledge base name must not be empty")
        return stripped

class UpdateKBRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Knowledge base name must not be empty")
        return stripped

class NewChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kb_id: str | None = Field(default=None, max_length=128)

class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1, max_length=16000)
    chat_id: str | None = Field(default=None, max_length=128)
    kb_id: str | None = Field(default=None, max_length=128)
    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=128)
    expected_version: int | None = Field(default=None, ge=0, le=2**53 - 1, strict=True)

    @field_validator("message")
    @classmethod
    def _validate_message(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Message must not be empty")
        return v

class OAuthExchangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(..., min_length=16, max_length=256)
    tx_verifier: str | None = Field(default=None, min_length=16, max_length=256)
    include_bearer_fallback: bool = False

class BearerFallbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bootstrap_proof: str = Field(..., min_length=16, max_length=256)

class TitleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=200)

    @field_validator("title")
    @classmethod
    def _validate_title(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Title must not be empty")
        return stripped
