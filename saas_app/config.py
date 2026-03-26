from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent
INSTANCE_DIR = BASE_DIR / "instance"
INSTANCE_DIR.mkdir(parents=True, exist_ok=True)


def build_default_sqlite_url() -> str:
    db_path = (INSTANCE_DIR / "x6_saas.db").resolve()
    return f"sqlite:///{db_path.as_posix()}"


class Settings(BaseSettings):
    app_name: str = "X6 多租户薪资系统"
    secret_key: str = "please-change-this-secret-key"
    database_url: str = build_default_sqlite_url()
    storage_root: str = str((BASE_DIR / "saas_storage").resolve())
    session_cookie_name: str = "x6_session"
    admin_username: str = "admin"
    admin_password: str = "change-this-admin-password"
    admin_display_name: str = "系统管理员"
    timezone: str = "Asia/Shanghai"

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
storage_root = Path(settings.storage_root).resolve()
storage_root.mkdir(parents=True, exist_ok=True)
