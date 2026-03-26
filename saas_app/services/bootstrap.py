from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..database import Base, engine
from ..models import User, UserRole
from ..security import hash_password


def init_database() -> None:
    Base.metadata.create_all(engine)


def ensure_default_admin(db: Session) -> None:
    admin = db.execute(select(User).where(User.username == settings.admin_username)).scalar_one_or_none()
    if admin:
        return
    db.add(
        User(
            username=settings.admin_username,
            password_hash=hash_password(settings.admin_password),
            display_name=settings.admin_display_name,
            role=UserRole.SUPER_ADMIN.value,
            tenant_id=None,
            is_active=True,
        )
    )
    db.commit()
