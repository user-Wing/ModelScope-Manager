from __future__ import annotations

import hashlib
import shutil
import subprocess
import uuid
from pathlib import Path

from .windows_integration import run_elevated_powershell, winfsp_installed


FFMPEG_ARCHIVE_SIZE = 27_210_043
FFMPEG_ARCHIVE_SHA256 = "cb3fa11b8b6421f8d53b51844ae1c847d41476cb08a205323db00e27d91ef3a8"
FFMPEG_REPOSITORY = "ARXChem/Software-List"
FFMPEG_REMOTE_PATH = "ffmpeg/FFmpeg.7z"
RCLONE_ARCHIVE_SIZE = 20_144_750
RCLONE_ARCHIVE_SHA256 = "6e44994065454e8aca1b92f5654a7d372028dffe2295a8e35c726d7248af610f"
RCLONE_REPOSITORY = "ARXChem/Software-List"
RCLONE_REMOTE_PATH = "rclone/rclone.7z"
WINFSP_INSTALLER_SIZE = 2_191_360
WINFSP_INSTALLER_SHA256 = "073a70e00f77423e34bed98b86e600def93393ba5822204fac57a29324db9f7a"
WINFSP_REPOSITORY = "ARXChem/Software-List"
WINFSP_REMOTE_PATH = "winfsp/winfsp2025.msi"


def _verify_file(path: Path, expected_size: int, expected_sha256: str, label: str) -> None:
    if not path.is_file() or path.stat().st_size != expected_size:
        raise ValueError(f"{label} 文件大小校验失败")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest().lower() != expected_sha256:
        raise ValueError(f"{label} SHA-256 校验失败")


def verify_ffmpeg_archive(path: Path) -> None:
    _verify_file(path, FFMPEG_ARCHIVE_SIZE, FFMPEG_ARCHIVE_SHA256, "FFmpeg 压缩包")


def find_installed_ffmpeg(directory: Path) -> Path | None:
    executable = directory / "ffmpeg.exe"
    return executable.resolve() if executable.is_file() else None


def verify_rclone_archive(path: Path) -> None:
    _verify_file(path, RCLONE_ARCHIVE_SIZE, RCLONE_ARCHIVE_SHA256, "rclone 压缩包")


def find_installed_rclone(directory: Path) -> Path | None:
    executable = directory / "rclone.exe"
    return executable.resolve() if executable.is_file() else None


def install_rclone(archive: Path, seven_zip: Path, destination: Path) -> Path:
    verify_rclone_archive(archive)
    if not seven_zip.is_file():
        raise FileNotFoundError(f"缺少 7z-zstd 解压工具：{seven_zip}")
    parent = destination.parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    staging = parent / f".rclone-install-{uuid.uuid4().hex}"
    backup = parent / f".rclone-backup-{uuid.uuid4().hex}"
    staging.mkdir(parents=True)
    try:
        process = subprocess.run(
            [str(seven_zip), "x", str(archive), f"-o{staging}", "-y", "-bso0", "-bsp0"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=600,
        )
        if process.returncode != 0:
            raise RuntimeError(process.stdout.strip() or f"7z-zstd 返回代码 {process.returncode}")
        executable = next(iter(sorted(staging.rglob("rclone.exe"), key=lambda item: len(item.parts))), None)
        if executable is None:
            raise FileNotFoundError("压缩包中未找到 rclone.exe")
        payload = executable.parent
        if destination.exists():
            destination.replace(backup)
        shutil.move(str(payload), str(destination))
        installed = find_installed_rclone(destination)
        if installed is None:
            raise FileNotFoundError("rclone 解压后主程序不存在")
        probe = subprocess.run(
            [str(installed), "version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=30,
        )
        if probe.returncode != 0:
            raise RuntimeError("rclone 安装后自检失败")
        if backup.exists():
            shutil.rmtree(backup)
        archive.unlink(missing_ok=True)
        return installed
    except Exception:
        if destination.exists() and backup.exists():
            shutil.rmtree(destination, ignore_errors=True)
        if backup.exists() and not destination.exists():
            backup.replace(destination)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def install_winfsp(installer: Path) -> None:
    _verify_file(installer, WINFSP_INSTALLER_SIZE, WINFSP_INSTALLER_SHA256, "WinFsp 安装包")
    escaped = str(installer.resolve()).replace("'", "''")
    run_elevated_powershell(
        "$p=Start-Process -FilePath 'msiexec.exe' -Wait -PassThru "
        f"-ArgumentList @('/i','\"{escaped}\"','/qn','/norestart','INSTALLLEVEL=1000'); "
        "if ($p.ExitCode -notin @(0,3010)) { throw ('WinFsp MSI 返回代码 ' + $p.ExitCode) }"
    )
    if not winfsp_installed():
        raise RuntimeError("WinFsp 安装完成后仍未检测到运行时")
    installer.unlink(missing_ok=True)


def install_ffmpeg(archive: Path, seven_zip: Path, destination: Path) -> Path:
    verify_ffmpeg_archive(archive)
    if not seven_zip.is_file():
        raise FileNotFoundError(f"缺少 7z-zstd 解压工具：{seven_zip}")
    parent = destination.parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    staging = parent / f".ffmpeg-install-{uuid.uuid4().hex}"
    backup = parent / f".ffmpeg-backup-{uuid.uuid4().hex}"
    staging.mkdir(parents=True)
    try:
        process = subprocess.run(
            [str(seven_zip), "x", str(archive), f"-o{staging}", "-y", "-bso0", "-bsp0"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=600,
        )
        if process.returncode != 0:
            raise RuntimeError(process.stdout.strip() or f"7z-zstd 返回代码 {process.returncode}")
        executable = next(iter(sorted(staging.rglob("ffmpeg.exe"), key=lambda item: len(item.parts))), None)
        if executable is None:
            raise FileNotFoundError("压缩包中未找到 ffmpeg.exe")
        payload = executable.parent
        if destination.exists():
            destination.replace(backup)
        shutil.move(str(payload), str(destination))
        installed = find_installed_ffmpeg(destination)
        if installed is None:
            raise FileNotFoundError("FFmpeg 解压后主程序不存在")
        probe = subprocess.run(
            [str(installed), "-version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=30,
        )
        if probe.returncode != 0:
            raise RuntimeError("FFmpeg 安装后自检失败")
        if backup.exists():
            shutil.rmtree(backup)
        archive.unlink(missing_ok=True)
        return installed
    except Exception:
        if destination.exists() and backup.exists():
            shutil.rmtree(destination, ignore_errors=True)
        if backup.exists() and not destination.exists():
            backup.replace(destination)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
