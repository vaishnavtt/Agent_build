from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application runtime settings and environment variables."""

    PROJECT_NAME: str = "AgentForge AI"
    VERSION: str = "1.0.0"
    API_V1_PREFIX: str = "/api/v1"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True

    # Database Configuration (SQLite default)
    DATABASE_URL: str = "sqlite:///./agentforge.db"

    # CORS configuration
    BACKEND_CORS_ORIGINS: List[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
    ]

    # AI Configuration (Coordinated with Members 1, 3, 5, and 6)
    GEMINI_API_KEY: str = ""
    GEMINI_DEFAULT_MODEL: str = "gemini-2.5-flash"
    GEMINI_REQUEST_TIMEOUT_SECONDS: int = 30
    GEMINI_MAX_RETRIES: int = 2
    GEMINI_DIAGNOSIS_MODEL: str = "gemini-2.5-flash"
    SUPPORTED_GEMINI_MODELS: List[str] = [
        "gemini-2.5-flash",
        "gemini-2.5-pro",
        "gemini-2.0-flash",
        "gemini-1.5-pro",
        "gemini-1.5-flash",
    ]

    # Execution Engine Configuration (Member 5 & Member 6)
    DEFAULT_TIMEOUT_SECONDS: int = 300
    AUTO_REPAIR_MAX_ATTEMPTS: int = 3

    model_config = SettingsConfigDict(
        env_file=(".env", "backend/.env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


settings = Settings()

