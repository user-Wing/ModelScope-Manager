"""Typora Custom Command adapter for the built-in ModelScope image bed."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
from typing import Sequence

from .app_helpers import is_supported_image_file
from .avif_converter import AvifOptions, find_ffmpeg
from .database import AccountStore, initialize_database
from .image_bed import ImageStore
from .image_upload import upload_image_file
from .service import ModelScopeService, Repository, normalize_remote_path
from .storage import (
    APP_DIR,
    DEVICE_ID_PATH,
    FOLDER_INDEX_PATH,
    IMAGE_CACHE_DIR,
    MANAGER_DB_PATH,
    DeviceIdentity,
    portable_settings,
)


def build_typora_command(
    account_id: str,
    repo: Repository,
    destination: str,
    app_dir: Path = APP_DIR,
    *,
    convert_avif: bool | None = None,
    avif_quality: int = 70,
) -> str:
    """Return a Windows-safe command; Typora appends image paths to it."""
    arguments = [
        str(app_dir / "runtime" / "python.exe"),
        "-s",
        str(app_dir / "modelscope_manager" / "typora_upload.py"),
        "--account-id",
        account_id,
        "--repo-type",
        repo.repo_type,
        "--repo-id",
        repo.repo_id,
        "--visibility",
        repo.visibility or "private",
        "--destination",
        normalize_remote_path(destination),
    ]
    if convert_avif is not None:
        arguments.append("--convert-avif" if convert_avif else "--no-convert-avif")
    if convert_avif:
        arguments.extend(("--avif-quality", str(max(1, min(100, int(avif_quality))))))
    return subprocess.list2cmdline(arguments)


def _setting_enabled(value: object) -> bool:
    return str(value).strip().casefold() == "true"


def _avif_options(
    settings, convert_avif: bool | None = None, quality: int | None = None,
) -> tuple[AvifOptions | None, Path | None]:
    enabled = _setting_enabled(settings.value("image/auto_avif", "false")) if convert_avif is None else convert_avif
    if not enabled:
        return None, None
    options = AvifOptions(
        quality=int(settings.value("image/avif_quality", 70)) if quality is None else max(1, min(100, quality)),
        speed=int(settings.value("image/avif_speed", 5)),
        chroma=str(settings.value("image/avif_chroma", "auto")),
        bit_depth=str(settings.value("image/avif_bit_depth", "auto")),
        keep_metadata=_setting_enabled(settings.value("image/avif_keep_metadata", "true")),
    )
    ffmpeg_path = find_ffmpeg()
    if ffmpeg_path is None:
        raise RuntimeError("自动转换为 AVIF 已启用，但未找到 FFmpeg")
    return options, ffmpeg_path


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Upload images through ModelScope Manager")
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--repo-type", choices=("model", "dataset"), required=True)
    parser.add_argument("--repo-id", required=True)
    parser.add_argument("--visibility", default="private")
    parser.add_argument("--destination", default="images")
    parser.add_argument("--convert-avif", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--avif-quality", type=int, choices=range(1, 101))
    parser.add_argument("images", nargs="+")
    return parser


def run(arguments: Sequence[str]) -> list[str]:
    args = _parser().parse_args(list(arguments))
    paths = [Path(raw).resolve() for raw in args.images]
    invalid = [str(path) for path in paths if not is_supported_image_file(path)]
    if invalid:
        raise ValueError("Unsupported or unreadable image: " + invalid[0])

    settings = portable_settings()
    device_id, identity_replaced = DeviceIdentity(DEVICE_ID_PATH).load_or_create()
    plaintext_storage = _setting_enabled(
        settings.value("experiments/plaintext_credentials", "false")
    )
    destroy_on_change = not _setting_enabled(
        settings.value("experiments/disable_device_destruction", "false")
    )
    initialize_database(MANAGER_DB_PATH, FOLDER_INDEX_PATH)
    account_store = AccountStore(
        MANAGER_DB_PATH,
        device_id,
        identity_replaced,
        plaintext_storage=plaintext_storage,
        destroy_on_device_change=destroy_on_change,
    )
    account = next(
        (candidate for candidate in account_store.list_accounts()
         if candidate.account_id == args.account_id and candidate.enabled),
        None,
    )
    if account is None or not account.token:
        raise RuntimeError("The selected account has no saved token")

    repo = Repository(args.repo_id, args.repo_type, args.visibility)
    destination = normalize_remote_path(args.destination)
    service = ModelScopeService(account.token)
    store = ImageStore(MANAGER_DB_PATH, IMAGE_CACHE_DIR)
    avif_options, ffmpeg_path = _avif_options(settings, args.convert_avif, args.avif_quality)
    records = [
        upload_image_file(
            store,
            account.account_id,
            service,
            repo,
            path,
            destination,
            avif_options=avif_options,
            ffmpeg_path=ffmpeg_path,
        )
        for path in paths
    ]
    return [record.direct_url for record in records]


def main(arguments: Sequence[str] | None = None) -> int:
    try:
        urls = run(sys.argv[1:] if arguments is None else arguments)
    except Exception as exc:
        print(f"Upload failed: {exc}", file=sys.stderr, flush=True)
        return 1
    for url in urls:
        print(url, flush=True)
    return 0
