"""Application configuration loaded from environment variables."""
from functools import lru_cache
from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    APP_NAME: str = "Face AI Attendance System"
    APP_VERSION: str = "2.4.0"
    APP_ENV: str = "development"
    DEBUG: bool = False
    TIMEZONE: str = "Asia/Kolkata"

    # Database (least-privilege app user configured via .env)
    DB_HOST: str = "127.0.0.1"
    DB_PORT: int = 3306
    DB_USER: str = "faceai_app"
    DB_PASSWORD: str = ""
    DB_NAME: str = "sbsteqgf_faceai"
    DATABASE_URL: str = ""
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_SSL_CA: str = ""

    # Security
    JWT_SECRET_KEY: str = ""
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    DASHBOARD_AUTH_EXPIRE_MINUTES: int = 10
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    SESSION_INACTIVITY_MINUTES: int = 30
    AUDIT_HMAC_KEY: str = ""
    COOKIE_SECURE: bool = False
    REQUIRE_EMAIL_VERIFICATION: bool = False
    MAX_REQUEST_BYTES: int = 10 * 1024 * 1024
    BIOMETRIC_ENCRYPTION_KEY: str = ""
    ALLOWED_ORIGINS: str = "http://localhost:8501,http://127.0.0.1:8501"
    RATE_LIMIT_REQUESTS_PER_MINUTE: int = 240
    AUTH_RATE_LIMIT_PER_MINUTE: int = 60
    MAX_LOGIN_ATTEMPTS: int = 5
    LOCKOUT_MINUTES: int = 15
    PROFILE_IMAGES_DIR: str = "./storage/profile_images"
    PROFILE_IMAGE_MAX_BYTES: int = 2 * 1024 * 1024

    # Service URLs & Server Binding (Windows 11 configurable host/port)
    BACKEND_HOST: str = "127.0.0.1"
    BACKEND_PORT: int = 8000
    FRONTEND_HOST: str = "127.0.0.1"
    FRONTEND_PORT: int = 8501
    BACKEND_API_URL: str = "http://127.0.0.1:8000"
    PUBLIC_APP_URL: str = "http://localhost:8501"

    # Computer Vision / Face Recognition
    FACE_MATCH_THRESHOLD: float = 0.45
    FACE_DUPLICATE_THRESHOLD: float = 0.55
    FACE_AMBIGUITY_MARGIN: float = 0.08
    FACE_AMBIGUITY_RUNNER_UP_FLOOR: float = 0.40
    MULTI_FRAME_CONSENSUS_FRAMES: int = 2
    SECONDARY_PIN_MAX_ATTEMPTS: int = 5
    SECONDARY_PIN_LOCKOUT_MINUTES: int = 10
    MIN_BLUR_LAPLACIAN: float = 45.0
    MIN_BRIGHTNESS: float = 45.0
    MAX_BRIGHTNESS: float = 235.0
    LIVENESS_MIN_SCORE: float = 0.35
    ANTISPOOF_V2_MODEL_PATH: str = "./models/anti_spoof/MiniFASNetV2.onnx"
    ANTISPOOF_V1SE_MODEL_PATH: str = "./models/anti_spoof/MiniFASNetV1SE.onnx"
    PAD_LIVE_THRESHOLD: float = 0.52
    PAD_ATTACK_THRESHOLD: float = 0.55
    LIVENESS_CHALLENGE_TTL_SECONDS: int = 90
    LIVENESS_MIN_CHALLENGE_FRAMES: int = 3
    INSIGHTFACE_MODEL_NAME: str = "buffalo_sc"
    INSIGHTFACE_ROOT: str = "./models/insightface"
    YOLO_FACE_MODEL_PATH: str = "./models/yolov8n-face.pt"
    MEDIAPIPE_MODEL_PATH: str = "./models/face_landmarker.task"

    # SMTP Email
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_NAME: str = "Face AI Attendance System"
    SMTP_USE_TLS: bool = True

    # Attendance defaults
    DEFAULT_SHIFT_START: str = "09:00"
    DEFAULT_SHIFT_END: str = "18:00"
    DEFAULT_GRACE_MINUTES: int = 15
    DEFAULT_LEAVE_CREDIT_POINTS: float = 1.0
    BIOMETRIC_RETENTION_DAYS: int = 365

    @property
    def sqlalchemy_database_url(self) -> str:
        if self.DATABASE_URL:
            return self.DATABASE_URL
        from urllib.parse import quote_plus
        pwd = quote_plus(self.DB_PASSWORD) if self.DB_PASSWORD else ""
        auth = f"{self.DB_USER}:{pwd}" if pwd else f"{self.DB_USER}"
        return f"mysql+pymysql://{auth}@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}?charset=utf8mb4"

    @property
    def cors_origins_list(self) -> List[str]:
        origins = [o.strip() for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]
        dynamic = [
            self.PUBLIC_APP_URL.strip(),
            f"http://localhost:{self.FRONTEND_PORT}",
            f"http://127.0.0.1:{self.FRONTEND_PORT}",
            f"http://{self.FRONTEND_HOST}:{self.FRONTEND_PORT}",
        ]
        seen = set()
        merged: List[str] = []
        for item in [*origins, *dynamic]:
            if item and item not in seen:
                seen.add(item)
                merged.append(item)
        return merged

    @property
    def smtp_configured(self) -> bool:
        return bool(self.SMTP_HOST and self.SMTP_USER and self.SMTP_PASSWORD)


@lru_cache()
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
