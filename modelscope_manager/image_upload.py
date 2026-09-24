"""Shared image-bed upload operation for the GUI and command-line client."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import uuid

from .app_helpers import repository_file_url, repository_is_public
from .avif_converter import AvifOptions, convert_to_avif
from .image_bed import ImageRecord, ImageStore
from .service import ModelScopeService, Repository, normalize_remote_path


def upload_image_file(
    store: ImageStore,
    account_id: str,
    service: ModelScopeService,
    repo: Repository,
    path: Path,
    destination: str,
    *,
    avif_options: AvifOptions | None = None,
    ffmpeg_path: Path | None = None,
    uploaded_at: datetime | None = None,
) -> ImageRecord:
    """Upload one image using the image-bed naming, dating, and cache rules."""
    upload_path = path
    converted_path: Path | None = None
    remote_file_name = path.name
    try:
        if avif_options is not None and path.suffix.lower() != ".avif":
            if ffmpeg_path is None:
                raise RuntimeError("未找到支持 AVIF 的 FFmpeg")
            converted_path = convert_to_avif(path, ffmpeg_path, avif_options)
            upload_path = converted_path
            remote_file_name = f"{path.stem}.avif"
        date_folder = (uploaded_at or datetime.now()).strftime("%Y/%m")
        remote_name = f"{uuid.uuid4().hex[:8]}_{remote_file_name}"
        remote_path = normalize_remote_path(destination, date_folder, remote_name)
        service.upload_file_as(repo, upload_path, remote_path)
        direct_url = repository_file_url(
            repo,
            remote_path,
            repository_is_public(repo, service.token),
        )
        return store.add(
            account_id,
            repo.repo_type,
            repo.repo_id,
            remote_path,
            direct_url,
            upload_path,
        )
    finally:
        if converted_path is not None:
            converted_path.unlink(missing_ok=True)
