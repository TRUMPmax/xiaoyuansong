import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, desc, func, select, update
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from .config import BASE_DIR, settings
from .database import SessionLocal, get_db
from .models import (
    ConfigFile,
    ConfigFileType,
    JobFile,
    JobFileCategory,
    JobFileType,
    JobRun,
    JobStatus,
    QuotaBalance,
    QuotaLedger,
    Tenant,
    User,
    UserRole,
)
from .security import hash_password, verify_password
from .services.bootstrap import ensure_default_admin, init_database
from .services.processing import generate_monthly_report, month_folder_name, monthly_summary_filename, run_pipeline
from .services.quota import add_quota, get_or_create_quota_balance, refresh_daily_quota_if_needed
from .services.storage import (
    copy_file,
    job_input_dir,
    job_output_dir,
    save_upload,
    slugify,
    tenant_config_dir,
    tenant_monthly_dir,
    tenant_monthly_root,
    tenant_root,
)


TEMPLATES_DIR = BASE_DIR / "saas_app" / "templates"
STATIC_DIR = BASE_DIR / "saas_app" / "static"

FILE_TYPE_LABELS = {
    ConfigFileType.ELE_MERCHANT_MAP.value: "饿了么商家分区表",
    ConfigFileType.MEITUAN_MERCHANT_MAP.value: "美团商家分区表",
    ConfigFileType.SALARY_GRADIENT.value: "骑手薪资梯度表",
}
JOB_FILE_TYPE_LABELS = {
    JobFileType.ELE_ORDERS.value: "饿了么订单表",
    JobFileType.MEITUAN_ORDERS.value: "美团订单表",
    JobFileType.SCHEDULE.value: "排班薪资表",
    JobFileType.RIDER_PUNCTUALITY.value: "骑手准时率",
    JobFileType.DISTRICT_PUNCTUALITY.value: "商圈准时率",
    JobFileType.CALCULATED_SCHEDULE.value: "已计算排班薪资表",
    JobFileType.MONTHLY_SUMMARY.value: "月度汇总",
    JobFileType.UNKNOWN_MERCHANTS.value: "商家 ID 维护表",
}
ROLE_LABELS = {
    UserRole.SUPER_ADMIN.value: "系统管理员",
    UserRole.TENANT_ADMIN.value: "运营商管理员",
    UserRole.OPERATOR.value: "普通操作员",
}
STATUS_LABELS = {
    JobStatus.PENDING.value: "待处理",
    JobStatus.RUNNING.value: "处理中",
    JobStatus.SUCCEEDED.value: "成功",
    JobStatus.FAILED.value: "失败",
}


app = FastAPI(title=settings.app_name)
app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie=settings.session_cookie_name)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.globals["APP_NAME"] = settings.app_name
templates.env.globals["FILE_TYPE_LABELS"] = FILE_TYPE_LABELS
templates.env.globals["JOB_FILE_TYPE_LABELS"] = JOB_FILE_TYPE_LABELS
templates.env.globals["ROLE_LABELS"] = ROLE_LABELS
templates.env.globals["STATUS_LABELS"] = STATUS_LABELS


def bootstrap_app() -> None:
    init_database()
    with SessionLocal() as db:
        ensure_default_admin(db)


bootstrap_app()


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=303)


def flash(request: Request, message: str, category: str = "info") -> None:
    flashes = request.session.setdefault("_flashes", [])
    flashes.append({"category": category, "message": message})
    request.session["_flashes"] = flashes


def pop_flashes(request: Request):
    flashes = request.session.get("_flashes", [])
    request.session["_flashes"] = []
    return flashes


def parse_optional_int(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return int(stripped)


def get_current_user_from_session(request: Request, db: Session) -> Optional[User]:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        request.session.clear()
        return None
    return user


def require_user(request: Request, db: Session):
    user = get_current_user_from_session(request, db)
    if user is None:
        flash(request, "请先登录。", "error")
        return redirect("/login")
    return user


def is_super_admin(user: User) -> bool:
    return user.role == UserRole.SUPER_ADMIN.value


def is_tenant_admin(user: User) -> bool:
    return user.role == UserRole.TENANT_ADMIN.value


def can_manage_users(user: User) -> bool:
    return is_super_admin(user) or is_tenant_admin(user)


def get_active_tenant(request: Request, db: Session, user: User) -> Optional[Tenant]:
    if is_super_admin(user):
        selected_id = request.session.get("selected_tenant_id")
        tenant = db.get(Tenant, selected_id) if selected_id else None
        if tenant is None:
            tenant = db.execute(select(Tenant).where(Tenant.is_active.is_(True)).order_by(Tenant.name)).scalars().first()
            if tenant:
                request.session["selected_tenant_id"] = tenant.id
        return tenant
    return user.tenant


def ensure_tenant_access(user: User, tenant: Optional[Tenant]) -> bool:
    if tenant is None:
        return False
    return is_super_admin(user) or user.tenant_id == tenant.id


def can_manage_target_user(manager: User, target: User) -> bool:
    if is_super_admin(manager):
        return target.role != UserRole.SUPER_ADMIN.value
    if is_tenant_admin(manager):
        return target.tenant_id == manager.tenant_id and target.role != UserRole.SUPER_ADMIN.value
    return False


def format_file_size(size: int) -> str:
    units = ["B", "KB", "MB", "GB"]
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def list_monthly_archive_groups(tenant_id: int):
    root = tenant_monthly_root(tenant_id)
    groups = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        stat = path.stat()
        relative_path = path.relative_to(root)
        group_label = relative_path.parts[0] if relative_path.parts else "未分类"
        group = groups.setdefault(
            group_label,
            {
                "label": group_label,
                "files": [],
                "latest_modified_at": datetime.fromtimestamp(0),
            },
        )
        modified_at = datetime.fromtimestamp(stat.st_mtime)
        group["files"].append(
            {
                "name": path.name,
                "relative_path": relative_path.as_posix(),
                "folder": path.parent.relative_to(root).as_posix(),
                "size": stat.st_size,
                "size_label": format_file_size(stat.st_size),
                "modified_at": modified_at,
            }
        )
        if modified_at > group["latest_modified_at"]:
            group["latest_modified_at"] = modified_at

    result = list(groups.values())
    for group in result:
        group["files"].sort(key=lambda item: item["modified_at"], reverse=True)
        group["file_count"] = len(group["files"])
    result.sort(key=lambda item: item["latest_modified_at"], reverse=True)
    return result


def list_job_archive_groups(db: Session, tenant_id: int):
    jobs = (
        db.execute(select(JobRun).where(JobRun.tenant_id == tenant_id).order_by(JobRun.created_at.desc()))
        .scalars()
        .all()
    )
    job_files = (
        db.execute(select(JobFile).where(JobFile.tenant_id == tenant_id).order_by(JobFile.created_at.asc()))
        .scalars()
        .all()
    )
    groups = {
        job.id: {
            "job": job,
            "label": f"{job.business_date.strftime('%Y年%m月%d日')} 历史文件备份",
            "files": [],
        }
        for job in jobs
    }
    for item in job_files:
        group = groups.get(item.job_run_id)
        if group is not None:
            group["files"].append(item)

    result = [group for group in groups.values() if group["files"]]
    for group in result:
        group["file_count"] = len(group["files"])
    return result


def resolve_monthly_archive_path(tenant_id: int, relative_path: str) -> Optional[Path]:
    root = tenant_monthly_root(tenant_id).resolve()
    candidate = (root / relative_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate if candidate.exists() and candidate.is_file() else None


def get_active_configs(db: Session, tenant_id: int):
    configs = (
        db.execute(
            select(ConfigFile)
            .where(ConfigFile.tenant_id == tenant_id)
            .order_by(ConfigFile.file_type, desc(ConfigFile.version_no))
        )
        .scalars()
        .all()
    )
    active_map = {}
    for item in configs:
        if item.is_active and item.file_type not in active_map:
            active_map[item.file_type] = item
    return configs, active_map


def get_dashboard_context(request: Request, db: Session, user: User):
    tenant = get_active_tenant(request, db, user)
    quota_balance = refresh_daily_quota_if_needed(db, tenant) if tenant else None
    configs, active_config_map = get_active_configs(db, tenant.id) if tenant else ([], {})
    jobs = (
        db.execute(
            select(JobRun)
            .where(JobRun.tenant_id == tenant.id)
            .order_by(JobRun.created_at.desc())
            .limit(10)
        )
        .scalars()
        .all()
        if tenant
        else []
    )
    tenants = db.execute(select(Tenant).order_by(Tenant.name)).scalars().all() if is_super_admin(user) else []
    users = (
        db.execute(select(User).where(User.tenant_id == tenant.id).order_by(User.created_at.desc())).scalars().all()
        if tenant and can_manage_users(user)
        else []
    )
    return {
        "request": request,
        "current_user": user,
        "active_tenant": tenant,
        "quota_balance": quota_balance,
        "configs": configs,
        "active_config_map": active_config_map,
        "jobs": jobs,
        "tenants": tenants,
        "tenant_users": users,
        "flashes": pop_flashes(request),
    }


def create_job_file_record(
    db: Session,
    tenant_id: int,
    job_id: int,
    category: str,
    file_type: str,
    path: Path,
    original_filename: Optional[str] = None,
) -> JobFile:
    record = JobFile(
        job_run_id=job_id,
        tenant_id=tenant_id,
        category=category,
        file_type=file_type,
        original_filename=original_filename or path.name,
        stored_path=str(path.resolve()),
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def remove_path(target: Path) -> None:
    if not target.exists():
        return
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
    else:
        target.unlink(missing_ok=True)


def restore_monthly_archive_after_job_delete(db: Session, job: JobRun) -> None:
    if job.status != JobStatus.SUCCEEDED.value:
        return

    date_prefix = job.business_date.strftime("%Y%m%d")
    monthly_dir = tenant_monthly_root(job.tenant_id) / month_folder_name(date_prefix)
    daily_archive_path = monthly_dir / f"{date_prefix}排班薪资表_已计算.xlsx"
    summary_path = monthly_dir / monthly_summary_filename(date_prefix)

    daily_archive_path.unlink(missing_ok=True)
    summary_path.unlink(missing_ok=True)

    fallback_job = (
        db.execute(
            select(JobRun)
            .where(
                JobRun.tenant_id == job.tenant_id,
                JobRun.business_date == job.business_date,
                JobRun.id != job.id,
                JobRun.status == JobStatus.SUCCEEDED.value,
            )
            .order_by(JobRun.created_at.desc())
        )
        .scalars()
        .first()
    )
    if fallback_job is not None:
        fallback_schedule = db.execute(
            select(JobFile).where(
                JobFile.job_run_id == fallback_job.id,
                JobFile.file_type == JobFileType.CALCULATED_SCHEDULE.value,
            )
        ).scalar_one_or_none()
        if fallback_schedule is not None and Path(fallback_schedule.stored_path).exists():
            copy_file(fallback_schedule.stored_path, monthly_dir, daily_archive_path.name)

    remaining_daily_files = [file_path for file_path in monthly_dir.glob("*.xlsx") if "薪资汇总" not in file_path.name]
    if remaining_daily_files:
        generate_monthly_report(monthly_dir, summary_path.name)
    elif monthly_dir.exists():
        remove_path(monthly_dir)


def delete_job_run(db: Session, job: JobRun) -> None:
    tenant = db.get(Tenant, job.tenant_id)
    if tenant is not None:
        ledger_delta = (
            db.execute(select(func.coalesce(func.sum(QuotaLedger.delta), 0)).where(QuotaLedger.job_run_id == job.id)).scalar() or 0
        )
        if ledger_delta:
            balance = get_or_create_quota_balance(db, tenant)
            balance.remaining_runs -= ledger_delta
            db.add(balance)

    restore_monthly_archive_after_job_delete(db, job)
    remove_path(Path(job.input_dir)) if job.input_dir else None
    remove_path(Path(job.output_dir)) if job.output_dir else None

    db.execute(delete(QuotaLedger).where(QuotaLedger.job_run_id == job.id))
    db.execute(delete(JobFile).where(JobFile.job_run_id == job.id))
    db.delete(job)
    db.commit()


def delete_tenant_data(db: Session, tenant: Tenant) -> None:
    remove_path(tenant_root(tenant.id))

    db.execute(delete(QuotaLedger).where(QuotaLedger.tenant_id == tenant.id))
    db.execute(delete(JobFile).where(JobFile.tenant_id == tenant.id))
    db.execute(delete(JobRun).where(JobRun.tenant_id == tenant.id))
    db.execute(delete(ConfigFile).where(ConfigFile.tenant_id == tenant.id))
    db.execute(delete(QuotaBalance).where(QuotaBalance.tenant_id == tenant.id))
    db.execute(delete(User).where(User.tenant_id == tenant.id))
    db.delete(tenant)
    db.commit()


def delete_user_account(db: Session, target: User) -> None:
    db.execute(update(ConfigFile).where(ConfigFile.uploaded_by_user_id == target.id).values(uploaded_by_user_id=None))
    db.execute(update(JobRun).where(JobRun.requested_by_user_id == target.id).values(requested_by_user_id=None))
    db.execute(update(QuotaLedger).where(QuotaLedger.user_id == target.id).values(user_id=None))
    db.delete(target)
    db.commit()


@app.on_event("startup")
def startup():
    bootstrap_app()


@app.get("/login")
def login_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user_from_session(request, db)
    if user is not None:
        return redirect("/")
    return templates.TemplateResponse(
        "login.html",
        {"request": request, "flashes": pop_flashes(request), "app_name": settings.app_name},
    )


@app.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = db.execute(select(User).where(User.username == username.strip())).scalar_one_or_none()
    if user is None or not user.is_active or not verify_password(password, user.password_hash):
        flash(request, "用户名或密码错误。", "error")
        return redirect("/login")

    request.session["user_id"] = user.id
    if is_super_admin(user):
        tenant = db.execute(select(Tenant).order_by(Tenant.name)).scalars().first()
        if tenant:
            request.session["selected_tenant_id"] = tenant.id
    flash(request, f"欢迎回来，{user.display_name}。", "success")
    return redirect("/")


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


@app.get("/")
def dashboard(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    return templates.TemplateResponse("dashboard.html", get_dashboard_context(request, db, user))


@app.post("/admin/switch-tenant")
async def switch_tenant(
    request: Request,
    tenant_id: int = Form(...),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not is_super_admin(user):
        flash(request, "只有系统管理员可以切换运营商。", "error")
        return redirect("/")
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        flash(request, "未找到指定运营商。", "error")
        return redirect("/")
    request.session["selected_tenant_id"] = tenant.id
    flash(request, f"已切换到运营商：{tenant.name}", "success")
    return redirect("/")


@app.post("/admin/create-tenant")
async def create_tenant(
    request: Request,
    name: str = Form(...),
    code: str = Form(""),
    initial_quota: str = Form("0"),
    daily_reset_amount: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not is_super_admin(user):
        flash(request, "只有系统管理员可以创建运营商。", "error")
        return redirect("/")

    tenant_code = slugify(code or name)
    exists = db.execute(select(Tenant).where(Tenant.code == tenant_code)).scalar_one_or_none()
    if exists:
        flash(request, "运营商编码已存在，请更换。", "error")
        return redirect("/")

    tenant = Tenant(code=tenant_code, name=name.strip(), is_active=True)
    db.add(tenant)
    db.commit()
    db.refresh(tenant)
    get_or_create_quota_balance(db, tenant)

    quota = parse_optional_int(initial_quota) or 0
    if quota:
        add_quota(db, tenant, quota, "manual_grant", "创建运营商时初始化次数", actor=user)

    reset_amount = parse_optional_int(daily_reset_amount)
    balance = get_or_create_quota_balance(db, tenant)
    balance.daily_reset_amount = reset_amount
    if reset_amount is not None:
        balance.last_reset_date = date.today()
        balance.remaining_runs = reset_amount
    db.add(balance)
    db.commit()

    request.session["selected_tenant_id"] = tenant.id
    flash(request, f"运营商 {tenant.name} 创建成功。", "success")
    return redirect("/")


@app.post("/admin/create-user")
async def create_user(
    request: Request,
    tenant_id: int = Form(...),
    username: str = Form(...),
    display_name: str = Form(...),
    password: str = Form(...),
    role: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not can_manage_users(user):
        flash(request, "当前账号没有创建用户的权限。", "error")
        return redirect("/")

    if is_super_admin(user):
        tenant = db.get(Tenant, tenant_id)
        if tenant is None:
            flash(request, "未找到所属运营商。", "error")
            return redirect("/")
        if role not in {UserRole.TENANT_ADMIN.value, UserRole.OPERATOR.value}:
            flash(request, "账号角色不合法。", "error")
            return redirect("/")
    else:
        tenant = get_active_tenant(request, db, user)
        if tenant is None:
            flash(request, "当前没有可管理的运营商。", "error")
            return redirect("/users")
        tenant_id = tenant.id
        role = UserRole.OPERATOR.value
    exists = db.execute(select(User).where(User.username == username.strip())).scalar_one_or_none()
    if exists:
        flash(request, "用户名已存在。", "error")
        return redirect("/users")

    db.add(
        User(
            tenant_id=tenant.id,
            username=username.strip(),
            display_name=display_name.strip(),
            password_hash=hash_password(password),
            role=role,
            is_active=True,
        )
    )
    db.commit()
    flash(request, f"账号 {username.strip()} 创建成功。", "success")
    return redirect("/users")


@app.post("/admin/adjust-quota")
async def adjust_quota(
    request: Request,
    tenant_id: int = Form(...),
    delta: int = Form(...),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not is_super_admin(user):
        flash(request, "只有系统管理员可以调整次数。", "error")
        return redirect("/")

    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        flash(request, "未找到指定运营商。", "error")
        return redirect("/")
    add_quota(db, tenant, delta, "manual_adjust", note or "后台手工调整", actor=user)
    flash(request, f"已为 {tenant.name} 调整 {delta} 次。", "success")
    return redirect("/")


@app.get("/users")
def users_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not can_manage_users(user):
        flash(request, "当前账号只能修改自己的密码。", "info")
        return redirect("/profile")

    tenant = get_active_tenant(request, db, user)
    if not ensure_tenant_access(user, tenant):
        flash(request, "当前没有可管理的运营商。", "error")
        return redirect("/")

    context = get_dashboard_context(request, db, user)
    context["managed_users"] = (
        db.execute(select(User).where(User.tenant_id == tenant.id).order_by(User.is_active.desc(), User.created_at.desc()))
        .scalars()
        .all()
    )
    return templates.TemplateResponse("users.html", context)


@app.post("/users/{user_id}/toggle-active")
async def toggle_user_active(user_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not can_manage_users(user):
        flash(request, "当前账号没有管理用户的权限。", "error")
        return redirect("/profile")

    target = db.get(User, user_id)
    if target is None or not can_manage_target_user(user, target):
        flash(request, "无权操作该账号。", "error")
        return redirect("/users")
    if target.id == user.id:
        flash(request, "不能停用自己当前登录的账号。", "error")
        return redirect("/users")

    target.is_active = not target.is_active
    db.add(target)
    db.commit()
    flash(request, f"账号 {target.username} 已{'启用' if target.is_active else '停用'}。", "success")
    return redirect("/users")


@app.post("/users/{user_id}/reset-password")
async def reset_user_password(
    user_id: int,
    request: Request,
    new_password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not can_manage_users(user):
        flash(request, "当前账号没有重置密码的权限。", "error")
        return redirect("/profile")

    target = db.get(User, user_id)
    if target is None or not can_manage_target_user(user, target):
        flash(request, "无权操作该账号。", "error")
        return redirect("/users")
    if len(new_password.strip()) < 6:
        flash(request, "新密码至少需要 6 位。", "error")
        return redirect("/users")

    target.password_hash = hash_password(new_password.strip())
    db.add(target)
    db.commit()
    flash(request, f"账号 {target.username} 的密码已重置。", "success")
    return redirect("/users")


@app.post("/users/{user_id}/delete")
async def delete_user(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not is_super_admin(user):
        flash(request, "只有系统管理员可以删除账号。", "error")
        return redirect("/users")

    target = db.get(User, user_id)
    if target is None or target.role == UserRole.SUPER_ADMIN.value:
        flash(request, "无权删除该账号。", "error")
        return redirect("/users")

    username = target.username
    delete_user_account(db, target)
    flash(request, f"账号 {username} 已删除。", "success")
    return redirect("/users")


@app.get("/profile")
def profile_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    return templates.TemplateResponse("profile.html", get_dashboard_context(request, db, user))


@app.post("/profile/change-password")
async def change_own_password(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not verify_password(current_password, user.password_hash):
        flash(request, "当前密码不正确。", "error")
        return redirect("/profile")
    if len(new_password.strip()) < 6:
        flash(request, "新密码至少需要 6 位。", "error")
        return redirect("/profile")
    if new_password != confirm_password:
        flash(request, "两次输入的新密码不一致。", "error")
        return redirect("/profile")
    user.password_hash = hash_password(new_password.strip())
    db.add(user)
    db.commit()
    flash(request, "密码修改成功。", "success")
    return redirect("/profile")


@app.get("/tenant-settings")
def tenant_settings_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not is_super_admin(user):
        flash(request, "只有系统管理员可以修改租户设置。", "error")
        return redirect("/")
    tenant = get_active_tenant(request, db, user)
    if tenant is None:
        flash(request, "请先创建或选择一个运营商。", "error")
        return redirect("/")
    context = get_dashboard_context(request, db, user)
    context["quota_balance"] = get_or_create_quota_balance(db, tenant)
    return templates.TemplateResponse("tenant_settings.html", context)


@app.post("/tenant-settings/update")
async def update_tenant_settings(
    request: Request,
    tenant_id: int = Form(...),
    name: str = Form(...),
    code: str = Form(...),
    daily_reset_amount: str = Form(""),
    is_active: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not is_super_admin(user):
        flash(request, "只有系统管理员可以修改租户设置。", "error")
        return redirect("/")

    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        flash(request, "未找到指定运营商。", "error")
        return redirect("/tenant-settings")

    tenant_code = slugify(code or name)
    exists = db.execute(select(Tenant).where(Tenant.code == tenant_code, Tenant.id != tenant.id)).scalar_one_or_none()
    if exists:
        flash(request, "运营商编码已存在，请更换。", "error")
        return redirect("/tenant-settings")

    tenant.name = name.strip()
    tenant.code = tenant_code
    tenant.is_active = is_active is not None
    db.add(tenant)

    balance = get_or_create_quota_balance(db, tenant)
    balance.daily_reset_amount = parse_optional_int(daily_reset_amount)
    db.add(balance)
    db.commit()
    flash(request, f"运营商 {tenant.name} 的设置已更新。", "success")
    return redirect("/tenant-settings")


@app.post("/tenant-settings/{tenant_id}/delete")
async def delete_tenant(
    tenant_id: int,
    request: Request,
    confirm_name: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not is_super_admin(user):
        flash(request, "只有系统管理员可以删除运营商。", "error")
        return redirect("/")

    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        flash(request, "未找到指定运营商。", "error")
        return redirect("/tenant-settings")
    if confirm_name.strip() != tenant.name:
        flash(request, "确认名称不匹配，未执行删除。", "error")
        return redirect("/tenant-settings")

    tenant_name = tenant.name
    delete_tenant_data(db, tenant)

    next_tenant = db.execute(select(Tenant).order_by(Tenant.name)).scalars().first()
    if next_tenant is not None:
        request.session["selected_tenant_id"] = next_tenant.id
    else:
        request.session.pop("selected_tenant_id", None)

    flash(request, f"运营商 {tenant_name} 已删除。", "success")
    return redirect("/")


@app.get("/configs")
def config_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    return templates.TemplateResponse("configs.html", get_dashboard_context(request, db, user))


@app.post("/configs/upload")
async def upload_config_file(
    request: Request,
    file_type: str = Form(...),
    activate: Optional[str] = Form(None),
    upload: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    tenant = get_active_tenant(request, db, user)
    if not ensure_tenant_access(user, tenant):
        flash(request, "当前没有可操作的运营商。", "error")
        return redirect("/configs")
    if file_type not in FILE_TYPE_LABELS:
        flash(request, "不支持的长期文件类型。", "error")
        return redirect("/configs")

    latest_version = db.execute(
        select(func.max(ConfigFile.version_no)).where(
            ConfigFile.tenant_id == tenant.id,
            ConfigFile.file_type == file_type,
        )
    ).scalar()
    version_no = (latest_version or 0) + 1
    target_dir = tenant_config_dir(tenant.id, file_type)
    saved_path = save_upload(upload, target_dir, f"v{version_no}")
    should_activate = activate is not None

    if should_activate:
        active_items = db.execute(
            select(ConfigFile).where(
                ConfigFile.tenant_id == tenant.id,
                ConfigFile.file_type == file_type,
                ConfigFile.is_active.is_(True),
            )
        ).scalars()
        for item in active_items:
            item.is_active = False
            db.add(item)

    config = ConfigFile(
        tenant_id=tenant.id,
        file_type=file_type,
        original_filename=upload.filename or saved_path.name,
        stored_path=str(saved_path.resolve()),
        version_no=version_no,
        is_active=should_activate,
        uploaded_by_user_id=user.id,
    )
    db.add(config)
    db.commit()
    flash(request, f"{FILE_TYPE_LABELS[file_type]} 已上传，版本 V{version_no}。", "success")
    return redirect("/configs")


@app.post("/configs/{config_id}/activate")
async def activate_config_file(config_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    config = db.get(ConfigFile, config_id)
    if config is None:
        flash(request, "未找到对应文件版本。", "error")
        return redirect("/configs")
    tenant = db.get(Tenant, config.tenant_id)
    if not ensure_tenant_access(user, tenant):
        flash(request, "无权操作该文件。", "error")
        return redirect("/configs")

    active_items = db.execute(
        select(ConfigFile).where(
            ConfigFile.tenant_id == config.tenant_id,
            ConfigFile.file_type == config.file_type,
            ConfigFile.is_active.is_(True),
        )
    ).scalars()
    for item in active_items:
        item.is_active = False
        db.add(item)
    config.is_active = True
    db.add(config)
    db.commit()
    flash(request, f"已启用版本 V{config.version_no}。", "success")
    return redirect("/configs")


@app.get("/configs/{config_id}/download")
def download_config_file(config_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    config = db.get(ConfigFile, config_id)
    if config is None:
        flash(request, "未找到文件。", "error")
        return redirect("/configs")
    tenant = db.get(Tenant, config.tenant_id)
    if not ensure_tenant_access(user, tenant):
        flash(request, "无权下载该文件。", "error")
        return redirect("/configs")
    return FileResponse(path=config.stored_path, filename=config.original_filename)


@app.get("/jobs")
def jobs_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    context = get_dashboard_context(request, db, user)
    tenant = context["active_tenant"]
    context["jobs"] = (
        db.execute(select(JobRun).where(JobRun.tenant_id == tenant.id).order_by(JobRun.created_at.desc())).scalars().all()
        if tenant
        else []
    )
    return templates.TemplateResponse("jobs.html", context)


@app.post("/jobs/run")
async def run_job(
    request: Request,
    business_date: str = Form(...),
    ele_orders: UploadFile = File(...),
    meituan_orders: UploadFile = File(...),
    schedule_file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    tenant = get_active_tenant(request, db, user)
    if not ensure_tenant_access(user, tenant):
        flash(request, "请先选择有效的运营商。", "error")
        return redirect("/jobs")

    try:
        business_day = datetime.strptime(business_date, "%Y-%m-%d").date()
    except ValueError:
        flash(request, "业务日期格式不正确。", "error")
        return redirect("/jobs")

    _, active_config_map = get_active_configs(db, tenant.id)
    missing_configs = [
        FILE_TYPE_LABELS[file_type]
        for file_type in [
            ConfigFileType.ELE_MERCHANT_MAP.value,
            ConfigFileType.MEITUAN_MERCHANT_MAP.value,
            ConfigFileType.SALARY_GRADIENT.value,
        ]
        if file_type not in active_config_map
    ]
    if missing_configs:
        flash(request, f"长期文件不完整，请先上传并启用：{'、'.join(missing_configs)}。", "error")
        return redirect("/jobs")

    job = JobRun(
        tenant_id=tenant.id,
        requested_by_user_id=user.id,
        business_date=business_day,
        status=JobStatus.RUNNING.value,
        input_dir="",
        output_dir="",
        quota_consumed=0,
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    input_dir = job_input_dir(tenant.id, job.id)
    output_dir = job_output_dir(tenant.id, job.id)
    job.input_dir = str(input_dir.resolve())
    job.output_dir = str(output_dir.resolve())
    db.add(job)
    db.commit()

    ele_path = save_upload(ele_orders, input_dir, "ele")
    mt_path = save_upload(meituan_orders, input_dir, "mt")
    schedule_path = save_upload(schedule_file, input_dir, "schedule")

    create_job_file_record(db, tenant.id, job.id, JobFileCategory.INPUT.value, JobFileType.ELE_ORDERS.value, ele_path, ele_orders.filename)
    create_job_file_record(db, tenant.id, job.id, JobFileCategory.INPUT.value, JobFileType.MEITUAN_ORDERS.value, mt_path, meituan_orders.filename)
    create_job_file_record(db, tenant.id, job.id, JobFileCategory.INPUT.value, JobFileType.SCHEDULE.value, schedule_path, schedule_file.filename)

    date_prefix = business_day.strftime("%Y%m%d")
    if not is_super_admin(user):
        try:
            add_quota(db, tenant, -1, "job_consume", "执行每日计算", actor=user, job_run_id=job.id)
            job.quota_consumed = 1
            db.add(job)
            db.commit()
        except ValueError as exc:
            job.status = JobStatus.FAILED.value
            job.error_message = str(exc)
            job.completed_at = datetime.utcnow()
            db.add(job)
            db.commit()
            flash(request, str(exc), "error")
            return redirect(f"/jobs/{job.id}")

    try:
        monthly_dir = tenant_monthly_dir(tenant.id, month_folder_name(date_prefix))
        pipeline = run_pipeline(
            date_prefix=date_prefix,
            ele_orders_file=ele_path,
            meituan_orders_file=mt_path,
            salary_file=schedule_path,
            ele_merchants_file=Path(active_config_map[ConfigFileType.ELE_MERCHANT_MAP.value].stored_path),
            meituan_merchants_file=Path(active_config_map[ConfigFileType.MEITUAN_MERCHANT_MAP.value].stored_path),
            gradient_file=Path(active_config_map[ConfigFileType.SALARY_GRADIENT.value].stored_path),
            output_dir=output_dir,
            monthly_dir=monthly_dir,
        )

        create_job_file_record(db, tenant.id, job.id, JobFileCategory.OUTPUT.value, JobFileType.RIDER_PUNCTUALITY.value, pipeline.rider_punctuality)
        create_job_file_record(db, tenant.id, job.id, JobFileCategory.OUTPUT.value, JobFileType.DISTRICT_PUNCTUALITY.value, pipeline.district_punctuality)
        create_job_file_record(db, tenant.id, job.id, JobFileCategory.OUTPUT.value, JobFileType.CALCULATED_SCHEDULE.value, pipeline.calculated_schedule)
        create_job_file_record(db, tenant.id, job.id, JobFileCategory.OUTPUT.value, JobFileType.MONTHLY_SUMMARY.value, pipeline.monthly_summary)
        if pipeline.unknown_merchants is not None:
            create_job_file_record(db, tenant.id, job.id, JobFileCategory.OUTPUT.value, JobFileType.UNKNOWN_MERCHANTS.value, pipeline.unknown_merchants)

        job.status = JobStatus.SUCCEEDED.value
        job.completed_at = datetime.utcnow()
        if pipeline.unresolved_areas:
            job.error_message = "以下细分区域未匹配梯度配置：" + "、".join(pipeline.unresolved_areas)
        db.add(job)
        db.commit()
        flash(request, "每日计算已完成。", "success")
    except Exception as exc:
        if job.quota_consumed:
            add_quota(db, tenant, 1, "job_refund", "任务失败退回次数", actor=user, job_run_id=job.id)
            job.quota_consumed = 0
        job.status = JobStatus.FAILED.value
        job.error_message = str(exc)
        job.completed_at = datetime.utcnow()
        db.add(job)
        db.commit()
        flash(request, f"计算失败：{exc}", "error")

    return redirect(f"/jobs/{job.id}")


@app.get("/jobs/{job_id}")
def job_detail(job_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    job = db.get(JobRun, job_id)
    if job is None:
        flash(request, "未找到任务。", "error")
        return redirect("/jobs")
    tenant = db.get(Tenant, job.tenant_id)
    if not ensure_tenant_access(user, tenant):
        flash(request, "无权查看该任务。", "error")
        return redirect("/jobs")

    files = db.execute(select(JobFile).where(JobFile.job_run_id == job.id).order_by(JobFile.created_at.asc())).scalars().all()
    context = get_dashboard_context(request, db, user)
    context.update({"job": job, "job_files": files})
    return templates.TemplateResponse("job_detail.html", context)


@app.post("/jobs/{job_id}/delete")
async def delete_job(job_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not is_super_admin(user):
        flash(request, "只有系统管理员可以删除任务。", "error")
        return redirect("/jobs")

    job = db.get(JobRun, job_id)
    if job is None:
        flash(request, "未找到任务。", "error")
        return redirect("/jobs")

    tenant = db.get(Tenant, job.tenant_id)
    if not ensure_tenant_access(user, tenant):
        flash(request, "无权删除该任务。", "error")
        return redirect("/jobs")

    job_label = f"{job.business_date} / #{job.id}"
    delete_job_run(db, job)
    flash(request, f"任务 {job_label} 已删除。", "success")
    return redirect("/jobs")


@app.get("/job-files/{file_id}/download")
def download_job_file(file_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    job_file = db.get(JobFile, file_id)
    if job_file is None:
        flash(request, "未找到文件。", "error")
        return redirect("/jobs")
    tenant = db.get(Tenant, job_file.tenant_id)
    if not ensure_tenant_access(user, tenant):
        flash(request, "无权下载该文件。", "error")
        return redirect("/jobs")
    return FileResponse(path=job_file.stored_path, filename=job_file.original_filename)


@app.get("/quota-ledgers")
def quota_ledgers(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    tenant = get_active_tenant(request, db, user)
    if not ensure_tenant_access(user, tenant):
        flash(request, "当前没有可查看的运营商。", "error")
        return redirect("/")

    context = get_dashboard_context(request, db, user)
    context["ledgers"] = (
        db.execute(select(QuotaLedger).where(QuotaLedger.tenant_id == tenant.id).order_by(QuotaLedger.created_at.desc()).limit(50))
        .scalars()
        .all()
    )
    return templates.TemplateResponse("quota_ledgers.html", context)


@app.get("/archives")
def archives_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    tenant = get_active_tenant(request, db, user)
    if not ensure_tenant_access(user, tenant):
        flash(request, "当前没有可查看的运营商。", "error")
        return redirect("/")

    context = get_dashboard_context(request, db, user)
    context["job_archive_groups"] = list_job_archive_groups(db, tenant.id)
    context["monthly_archive_groups"] = list_monthly_archive_groups(tenant.id)
    return templates.TemplateResponse("archives.html", context)


@app.get("/archives/monthly")
def download_monthly_archive(path: str, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    tenant = get_active_tenant(request, db, user)
    if not ensure_tenant_access(user, tenant):
        flash(request, "当前没有可查看的运营商。", "error")
        return redirect("/")

    file_path = resolve_monthly_archive_path(tenant.id, path)
    if file_path is None:
        flash(request, "未找到指定归档文件。", "error")
        return redirect("/archives")
    return FileResponse(path=str(file_path), filename=file_path.name)


@app.get("/healthz")
def healthz():
    return {"status": "ok", "app": settings.app_name}
