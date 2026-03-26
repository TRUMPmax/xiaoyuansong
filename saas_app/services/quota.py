from datetime import date
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import QuotaBalance, QuotaLedger, Tenant, User


def get_or_create_quota_balance(db: Session, tenant: Tenant) -> QuotaBalance:
    balance = db.execute(select(QuotaBalance).where(QuotaBalance.tenant_id == tenant.id)).scalar_one_or_none()
    if balance is None:
        balance = QuotaBalance(tenant_id=tenant.id, remaining_runs=0)
        db.add(balance)
        db.commit()
        db.refresh(balance)
    return balance


def refresh_daily_quota_if_needed(db: Session, tenant: Tenant) -> QuotaBalance:
    balance = get_or_create_quota_balance(db, tenant)
    today = date.today()
    if balance.daily_reset_amount is not None and balance.last_reset_date != today:
        old_value = balance.remaining_runs
        balance.remaining_runs = balance.daily_reset_amount
        balance.last_reset_date = today
        db.add(balance)
        db.add(
            QuotaLedger(
                tenant_id=tenant.id,
                delta=balance.remaining_runs - old_value,
                reason="daily_reset",
                note=f"每日自动刷新到 {balance.daily_reset_amount} 次",
            )
        )
        db.commit()
        db.refresh(balance)
    return balance


def add_quota(
    db: Session,
    tenant: Tenant,
    delta: int,
    reason: str,
    note: Optional[str] = None,
    actor: Optional[User] = None,
    job_run_id: Optional[int] = None,
) -> QuotaBalance:
    balance = refresh_daily_quota_if_needed(db, tenant)
    balance.remaining_runs += delta
    db.add(balance)
    db.add(
        QuotaLedger(
            tenant_id=tenant.id,
            user_id=actor.id if actor else None,
            job_run_id=job_run_id,
            delta=delta,
            reason=reason,
            note=note,
        )
    )
    db.commit()
    db.refresh(balance)
    return balance


def consume_quota_for_job(db: Session, tenant: Tenant, actor: Optional[User], job_run_id: Optional[int] = None) -> QuotaBalance:
    balance = refresh_daily_quota_if_needed(db, tenant)
    if balance.remaining_runs <= 0:
        raise ValueError("当前剩余次数不足，请联系管理员充值或补充额度。")
    return add_quota(
        db,
        tenant=tenant,
        delta=-1,
        reason="job_consume",
        note="执行每日计算",
        actor=actor,
        job_run_id=job_run_id,
    )
