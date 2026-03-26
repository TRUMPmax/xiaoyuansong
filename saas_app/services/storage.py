import re
import shutil
from pathlib import Path
from typing import Optional, Union
from uuid import uuid4

from fastapi import UploadFile

from ..config import storage_root


def slugify(value: str) -> str:
    text = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", value.strip().lower())
    text = re.sub(r"-{2,}", "-", text).strip("-")
    return text or uuid4().hex[:8]


def safe_filename(filename: str) -> str:
    path = Path(filename or "file")
    stem = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", path.stem).strip("_") or "file"
    suffix = "".join(path.suffixes)
    return f"{stem}{suffix}"


def tenant_root(tenant_id: int) -> Path:
    path = storage_root / f"tenant_{tenant_id}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def tenant_config_dir(tenant_id: int, file_type: str) -> Path:
    path = tenant_root(tenant_id) / "configs" / file_type
    path.mkdir(parents=True, exist_ok=True)
    return path


def tenant_jobs_dir(tenant_id: int) -> Path:
    path = tenant_root(tenant_id) / "jobs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def job_input_dir(tenant_id: int, job_id: int) -> Path:
    path = tenant_jobs_dir(tenant_id) / f"job_{job_id}" / "input"
    path.mkdir(parents=True, exist_ok=True)
    return path


def job_output_dir(tenant_id: int, job_id: int) -> Path:
    path = tenant_jobs_dir(tenant_id) / f"job_{job_id}" / "output"
    path.mkdir(parents=True, exist_ok=True)
    return path


def tenant_monthly_dir(tenant_id: int, folder_name: str) -> Path:
    path = tenant_root(tenant_id) / "monthly" / folder_name
    path.mkdir(parents=True, exist_ok=True)
    return path


def tenant_monthly_root(tenant_id: int) -> Path:
    path = tenant_root(tenant_id) / "monthly"
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_upload(upload: UploadFile, target_dir: Path, name_prefix: Optional[str] = None) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    filename = safe_filename(upload.filename or "upload.bin")
    if name_prefix:
        filename = f"{name_prefix}_{filename}"
    path = target_dir / filename
    with path.open("wb") as output:
        shutil.copyfileobj(upload.file, output)
    upload.file.close()
    return path


def copy_file(source_path: Union[str, Path], target_dir: Path, target_name: Optional[str] = None) -> Path:
    source = Path(source_path)
    target_dir.mkdir(parents=True, exist_ok=True)
    destination = target_dir / (target_name or source.name)
    shutil.copy2(source, destination)
    return destination
