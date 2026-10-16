from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Callable, Iterable
import re
import threading
from urllib.parse import parse_qs, quote, unquote, urlparse, urlsplit

from .http_security import modelscope_token_headers
from .local_paths import iter_contained_files, validate_upload_source
from .transfer_policy import SharedRateLimiter

if TYPE_CHECKING:
    from .web_session import ModelScopeWebSession


SUPPORTED_REPO_TYPES = ("model", "dataset")
REPOSITORY_PAGE_SIZE = 50
DATASET_FILE_PAGE_SIZE = 3000
MAX_MODEL_UPLOAD_FILE_SIZE = 100 * 1024**3


_UPLOAD_LIMITER = SharedRateLimiter()
_SDK_UPLOAD_LOCK = threading.RLock()
_UPLOAD_PROGRESS = threading.local()


def configure_upload_limit_supplier(supplier: Callable[[], int]) -> None:
    """Install one process-wide aggregate limiter into the bundled SDK stream.

    The SDK can upload folder members on worker threads, so limiting the shared
    counted stream keeps the configured value aggregate rather than per file.
    """
    global _UPLOAD_LIMITER
    _UPLOAD_LIMITER = SharedRateLimiter(supplier)


def _install_sdk_upload_limit() -> None:
    """Patch the SDK only when the first ModelScope service is constructed."""
    import modelscope_hub._upload as upload_module

    stream_class = upload_module._CountedReadStream
    if getattr(stream_class, "_modelscope_manager_limited", False):
        return
    original_read = stream_class.read

    def limited_read(stream, size: int = -1):
        chunk = original_read(stream, size)
        _UPLOAD_LIMITER.throttle(len(chunk))
        return chunk

    stream_class.read = limited_read
    stream_class._modelscope_manager_limited = True

    manager_class = upload_module.UploadManager
    if not getattr(manager_class, "_modelscope_manager_normal_limited", False):
        original_build_operation = manager_class._build_operation

        def limited_build_operation(manager, *args, **kwargs):
            operation = original_build_operation(manager, *args, **kwargs)
            if operation.get("type") == "normal":
                _UPLOAD_LIMITER.throttle(int(operation.get("size", 0)))
            return operation

        manager_class._build_operation = limited_build_operation
        manager_class._modelscope_manager_normal_limited = True


def parse_modelscope_repository_url(value: str) -> "Repository":
    """Parse a public ModelScope model/dataset page into a repository identity."""
    raw = value.strip()
    if not raw:
        raise ValueError("请输入 ModelScope 数据集或模型链接")
    parsed = urlparse(raw if "://" in raw else "https://" + raw)
    host = (parsed.hostname or "").lower()
    if host not in {"modelscope.cn", "www.modelscope.cn", "modelscope.ai", "www.modelscope.ai"}:
        raise ValueError("仅支持 ModelScope 官方链接")
    parts = [unquote(part) for part in parsed.path.split("/") if part]
    if len(parts) < 3 or parts[0].lower() not in {"datasets", "models"}:
        raise ValueError("链接格式应为 /datasets/账户/仓库 或 /models/账户/仓库")
    repo_type = "dataset" if parts[0].lower() == "datasets" else "model"
    owner, name = parts[1].strip(), parts[2].strip()
    if not owner or not name or owner in {".", ".."} or name in {".", ".."}:
        raise ValueError("链接中缺少账户或仓库名称")
    return Repository(f"{owner}/{name}", repo_type, "public")


def parse_modelscope_repository_location(value: str) -> tuple["Repository", str]:
    """Parse a repository URL and an optional /files subdirectory mount root."""
    repo = parse_modelscope_repository_url(value)
    parsed = urlparse(value.strip() if "://" in value else "https://" + value.strip())
    parts = [unquote(part) for part in parsed.path.split("/") if part]
    root = ""
    if len(parts) > 3:
        tail = parts[3:]
        if tail and tail[0].lower() in {"files", "tree", "blob"}:
            tail = tail[1:]
        if tail and tail[0].lower() in {"master", "main"}:
            tail = tail[1:]
        root = normalize_remote_path(*tail)
    query = parse_qs(parsed.query)
    query_path = next((
        query[key][0]
        for key in ("path", "Path", "FilePath", "folder", "Folder")
        if query.get(key)
    ), "")
    if query_path:
        root = normalize_remote_path(unquote(query_path))
    return repo, root


def normalize_remote_path(*parts: str) -> str:
    """Join user-entered repository paths without allowing traversal."""
    clean: list[str] = []
    for raw in parts:
        raw = (raw or "").replace("\\", "/")
        for part in PurePosixPath(raw).parts:
            if part in ("", ".", "/"):
                continue
            if part == "..":
                raise ValueError("仓库路径不能包含 '..'")
            clean.append(part.strip("/"))
    return "/".join(filter(None, clean))


def repository_directories(paths: Iterable[str]) -> set[str]:
    """Infer directory nodes from a flat repository tree response."""
    directories: set[str] = set()
    for raw in paths:
        parts = [part for part in raw.replace("\\", "/").split("/") if part]
        for index in range(1, len(parts)):
            directories.add("/".join(parts[:index]))
    return directories


class _CallbackTqdm:
    """Minimal tqdm-compatible object used to surface SDK byte progress."""

    def __init__(self, iterable=None, *, total=None, unit=None, callback=None, **kwargs):
        self.iterable = iterable
        self.total = total
        self.unit = unit
        self.callback = callback if unit == "B" else None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def __iter__(self):
        return iter(self.iterable or ())

    def update(self, amount=1):
        if self.callback:
            self.callback(int(amount))

    def close(self):
        return None

    def set_postfix(self, *args, **kwargs):
        return None


@dataclass(frozen=True)
class Repository:
    repo_id: str
    repo_type: str
    visibility: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class RemoteEntry:
    path: str
    size: int = 0
    sha256: str = ""
    is_dir: bool = False
    blob_id: str = ""
    last_modified: str = ""
    storage: str = ""


def _metadata_time_text(value: Any) -> str:
    if value in (None, ""):
        return ""
    raw = str(value)
    try:
        stamp = float(raw)
        if stamp > 10_000_000_000:
            stamp /= 1000.0
        return datetime.fromtimestamp(stamp).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError, OSError, OverflowError):
        return raw


def oversized_upload_files(
    paths: Iterable[Path],
    limit: int = MAX_MODEL_UPLOAD_FILE_SIZE,
) -> list[Path]:
    oversized: list[Path] = []
    for path in paths:
        for candidate in iter_contained_files(path):
            try:
                if candidate.stat().st_size > limit:
                    oversized.append(candidate.resolve())
            except OSError:
                continue
    return oversized


class ModelScopeService:
    """Small adapter around modelscope-hub so the GUI stays SDK-version agnostic."""

    def __init__(self, token: str = "", require_token: bool = True):
        token = token.strip()
        if require_token and not token:
            raise ValueError("请输入访问令牌")
        from modelscope_hub import HubApi
        _install_sdk_upload_limit()

        self.api = HubApi(token=token)
        self.token = token
        self.user: Any | None = None

    def reconnect(self) -> None:
        """Discard pooled upload connections while retaining the account token."""
        from modelscope_hub import HubApi

        old_api = self.api
        self.api = HubApi(token=self.token)
        for client_name in ("legacy", "openapi"):
            session = getattr(getattr(old_api, client_name, None), "_session", None)
            if session is not None:
                session.close()

    def verify(self) -> str:
        self.user = self.api.whoami()
        username = getattr(self.user, "username", None)
        if not username:
            payload = self.api.openapi.get_current_user()
            if isinstance(payload, dict):
                username = next(
                    (payload.get(key) for key in ("Username", "username", "name", "preferred_username") if payload.get(key)),
                    None,
                )
            if username:
                self.user.username = str(username)
        if not username:
            raise RuntimeError("令牌验证成功，但未能取得用户名")
        return str(username)

    def list_repositories(self, types: Iterable[str] = SUPPORTED_REPO_TYPES) -> list[Repository]:
        if self.user is None:
            self.verify()
        owner = str(getattr(self.user, "username", "")) or None
        output: list[Repository] = []
        for repo_type in types:
            page = 1
            while True:
                result = self.api.list_repos(
                    repo_type,
                    owner=owner,
                    page_number=page,
                    page_size=REPOSITORY_PAGE_SIZE,
                )
                items = list(getattr(result, "items", result or []))
                for item in items:
                    item_owner = str(getattr(item, "owner", "") or owner or "")
                    name = str(getattr(item, "name", ""))
                    repo_id = f"{item_owner}/{name}" if item_owner and name else str(getattr(item, "id", ""))
                    if not repo_id:
                        continue
                    visibility = str(getattr(item, "visibility", "") or ("private" if getattr(item, "private", False) else "public"))
                    updated = str(getattr(item, "last_modified", "") or "")
                    output.append(Repository(repo_id, repo_type, visibility, updated))
                total = int(getattr(result, "total_count", len(items)) or len(items))
                if not items or page * REPOSITORY_PAGE_SIZE >= total:
                    break
                page += 1
        return sorted(output, key=lambda value: (value.repo_type, value.repo_id.lower()))

    def list_entries(self, repo: Repository) -> list[RemoteEntry]:
        if repo.repo_type == "dataset" and hasattr(self.api.legacy, "list_dataset_files_paginated"):
            # The generic dataset tree endpoint returns only its first page.
            # Use the SDK's paginator so large repositories are not truncated.
            files = self.api.legacy.list_dataset_files_paginated(
                repo.repo_id,
                page_size=DATASET_FILE_PAGE_SIZE,
            )
        else:
            files = self.api.list_repo_files(repo.repo_id, repo.repo_type, recursive=True)

        entries: dict[str, RemoteEntry] = {}
        for item in files:
            if isinstance(item, dict):
                path = item.get("Path") or item.get("path")
                entry_type = str(item.get("Type") or item.get("type") or "").lower()
                size = int(item.get("Size") or item.get("size") or 0)
                sha256 = str(item.get("Sha256") or item.get("sha256") or "")
                blob_id = str(item.get("BlobId") or item.get("blob_id") or "")
                last_modified = _metadata_time_text(item.get("CommittedDate") or item.get("last_modified") or item.get("UpdatedAt"))
                lfs = item.get("Lfs") or item.get("lfs")
            else:
                path = getattr(item, "path", None)
                entry_type = str(getattr(item, "type", "") or "").lower()
                size = int(getattr(item, "size", 0) or 0)
                sha256 = str(getattr(item, "sha256", "") or "")
                blob_id = str(getattr(item, "blob_id", "") or "")
                last_modified = _metadata_time_text(getattr(item, "last_modified", ""))
                lfs = getattr(item, "lfs", None)
            if path:
                normalized = str(path).replace("\\", "/").strip("/")
                entries[normalized] = RemoteEntry(
                    path=normalized,
                    size=size,
                    sha256=sha256,
                    is_dir=entry_type in {"tree", "directory", "dir", "folder"},
                    blob_id=blob_id,
                    last_modified=last_modified,
                    storage="LFS" if lfs else ("Directory" if entry_type in {"tree", "directory", "dir", "folder"} else "Git"),
                )
        return sorted(entries.values(), key=lambda entry: entry.path)

    def list_files(self, repo: Repository) -> list[str]:
        return [entry.path for entry in self.list_entries(repo)]

    def get_revision_state(self, repo: Repository) -> str:
        """Return a lightweight master-branch change token, or an empty fallback.

        ModelScope repositories expose the exact Git master ref through smart
        HTTP.  The revisions endpoint remains a compatibility fallback, but
        ModelScope does not currently expose a public commit-diff/deletion
        feed.  An empty return value deliberately means "unknown" so callers
        fall back to a full listing rather than risking a stale index.
        """
        kind = "datasets" if repo.repo_type == "dataset" else "models"
        repo_id = quote(repo.repo_id.strip("/"), safe="/")
        session = getattr(getattr(self.api, "legacy", None), "_session", None)
        if session is None:
            return ""
        git_prefix = "datasets/" if repo.repo_type == "dataset" else ""
        git_url = f"https://www.modelscope.cn/{git_prefix}{repo_id}.git/info/refs?service=git-upload-pack"
        try:
            with session.get(
                git_url,
                headers={
                    "Accept": "application/x-git-upload-pack-advertisement",
                    "User-Agent": "git/2.45 ModelScope-Manager/1.0.10",
                },
                timeout=20,
            ) as response:
                response.raise_for_status()
                content = bytes(response.content)
            match = re.search(
                rb"(?:^|\n)[0-9a-f]{4}([0-9a-f]{40,64}) refs/heads/master(?:\n|\x00)",
                content,
            )
            if match:
                return "git:" + match.group(1).decode("ascii")
        except Exception:
            pass
        # Older/private endpoints may not advertise Git refs.  Keep the
        # documented revisions API as a conservative timestamp fallback.
        url = f"https://modelscope.cn/api/v1/{kind}/{repo_id}/revisions"
        try:
            with session.get(url, timeout=20) as response:
                response.raise_for_status()
                body = response.json()
        except Exception:
            return ""
        if not isinstance(body, dict) or body.get("Success") is False:
            return ""
        data = body.get("Data", body)
        revision_map = data.get("RevisionMap", {}) if isinstance(data, dict) else {}
        branches = revision_map.get("Branches", []) if isinstance(revision_map, dict) else []
        for branch in branches if isinstance(branches, list) else []:
            if not isinstance(branch, dict):
                continue
            name = str(branch.get("Name") or branch.get("name") or branch.get("Revision") or "")
            if name not in {"master", "refs/heads/master"}:
                continue
            created = branch.get("CreatedAt") or branch.get("created_at") or branch.get("UpdatedAt") or ""
            revision = branch.get("Revision") or branch.get("revision") or name
            if created or revision:
                return f"master:{revision}:{created}"
        return ""

    def get_download_url(self, repo: Repository, remote_path: str) -> str:
        return self.api.legacy.get_download_url(
            repo.repo_id,
            repo.repo_type,
            remote_path,
            "master",
        )

    def download_to_file(self, repo: Repository, remote_path: str, target: Path) -> None:
        import requests

        url = self.get_download_url(repo, remote_path)
        headers = modelscope_token_headers(url, self.token)
        with requests.get(url, headers=headers, stream=True, timeout=30) as response:
            response.raise_for_status()
            with target.open("wb") as output:
                for chunk in response.iter_content(1024 * 1024):
                    if chunk:
                        output.write(chunk)

    @contextmanager
    def track_upload_progress(self, callback: Callable[[int], None]):
        """Bind the SDK byte counter to the current upload worker thread."""
        import modelscope_hub._upload as upload_module

        with _SDK_UPLOAD_LOCK:
            if not getattr(upload_module, "_modelscope_manager_progress", False):
                original_tqdm = upload_module.tqdm

                def progress_factory(iterable=None, **kwargs):
                    active_callback = getattr(_UPLOAD_PROGRESS, "callback", None)
                    if active_callback is not None and kwargs.get("unit") == "B":
                        return _CallbackTqdm(iterable, callback=active_callback, **kwargs)
                    return original_tqdm(iterable, **kwargs)

                upload_module.tqdm = progress_factory
                upload_module._modelscope_manager_progress = True

        previous = getattr(_UPLOAD_PROGRESS, "callback", None)
        _UPLOAD_PROGRESS.callback = callback
        try:
            yield
        finally:
            if previous is None:
                del _UPLOAD_PROGRESS.callback
            else:
                _UPLOAD_PROGRESS.callback = previous

    def upload_file(self, repo: Repository, local_path: Path, target_folder: str) -> Any:
        remote_path = normalize_remote_path(target_folder, local_path.name)
        return self.upload_file_as(repo, local_path, remote_path)

    def _ensure_serial_file_commits(self) -> None:
        """Keep blob transfers parallel while preventing same-branch commit races."""
        with _SDK_UPLOAD_LOCK:
            client = getattr(getattr(self.api, "uploader", None), "_client", None)
            if client is None or getattr(self, "_serialized_commit_client", None) is client:
                return
            original_create_commit = client.create_commit
            commit_lock = threading.Lock()

            def serialized_create_commit(*args, **kwargs):
                with commit_lock:
                    return original_create_commit(*args, **kwargs)

            client.create_commit = serialized_create_commit
            self._serialized_commit_client = client

    def upload_file_as(self, repo: Repository, local_path: Path, remote_path: str) -> Any:
        local_path = validate_upload_source(local_path)
        remote_path = normalize_remote_path(remote_path)
        self._ensure_serial_file_commits()
        return self.api.upload_file(
            repo.repo_id,
            repo.repo_type,
            str(local_path),
            remote_path,
            commit_message=f"Upload {local_path.name} via ModelScope Manager",
            disable_tqdm=True,
        )

    def get_download_headers(self, repo: Repository, download_url: str) -> dict[str, str]:
        """Return credentials scoped to the ModelScope URL used for resolution."""
        return modelscope_token_headers(download_url, self.token, include_session_cookie=True)

    def upload_folder(
        self,
        repo: Repository,
        local_path: Path,
        target_folder: str,
        keep_folder_name: bool = True,
        ignore_patterns: list[str] | None = None,
        max_workers: int | None = None,
    ) -> Any:
        local_path = validate_upload_source(local_path)
        remote_folder = normalize_remote_path(
            target_folder,
            local_path.name if keep_folder_name else "",
        )
        with _SDK_UPLOAD_LOCK:
            return self.api.upload_folder(
                repo.repo_id,
                repo.repo_type,
                str(local_path),
                path_in_repo=remote_folder,
                commit_message=f"Upload folder {local_path.name} via ModelScope Manager",
                ignore_patterns=ignore_patterns,
                max_workers=max_workers,
                disable_tqdm=True,
            )


class _ModelScopeCsrfAuth:
    def __init__(self, csrf_token: str):
        self.csrf_token = unquote(csrf_token)

    def __call__(self, request):
        host = (urlsplit(request.url).hostname or "").lower()
        if host == "modelscope.cn" or host.endswith(".modelscope.cn"):
            request.headers["X-CSRF-TOKEN"] = self.csrf_token
            request.headers.setdefault("Origin", "https://www.modelscope.cn")
        return request


class ModelScopeWebService(ModelScopeService):
    """Use a saved browser session through the SDK without exposing it as a Token."""

    def __init__(self, web_session: "ModelScopeWebSession"):
        from modelscope_hub import HubApi

        self.web_session = web_session
        self.api = HubApi(token=web_session.m_session_id)
        self.token = ""
        self.user: Any | None = None
        for client in (self.api.legacy, self.api.openapi):
            for name, value in web_session.cookies().items():
                client._session.cookies.set(name, value, domain=".modelscope.cn", path="/")
            client._session.auth = _ModelScopeCsrfAuth(web_session.csrf_token)

    def download_to_file(self, repo: Repository, remote_path: str, target: Path) -> None:
        import requests

        session = requests.Session()
        for name, value in self.web_session.cookies().items():
            session.cookies.set(name, value, domain=".modelscope.cn", path="/")
        session.auth = _ModelScopeCsrfAuth(self.web_session.csrf_token)
        with session.get(self.get_download_url(repo, remote_path), stream=True, timeout=30) as response:
            response.raise_for_status()
            with target.open("wb") as output:
                for chunk in response.iter_content(1024 * 1024):
                    if chunk:
                        output.write(chunk)

    def get_download_headers(self, repo: Repository, download_url: str) -> dict[str, str]:
        host = (urlsplit(download_url).hostname or "").lower().rstrip(".")
        if host != "modelscope.cn" and not host.endswith(".modelscope.cn"):
            return {}
        cookies = self.web_session.cookies()
        headers = {"Cookie": "; ".join(f"{name}={value}" for name, value in cookies.items())}
        if self.web_session.csrf_token:
            headers["X-CSRF-TOKEN"] = unquote(self.web_session.csrf_token)
            headers["Origin"] = "https://www.modelscope.cn"
        return headers

    def upload_file_as(self, repo: Repository, local_path: Path, remote_path: str) -> Any:
        raise RuntimeError("网页登录账户不用于上传，请添加可访问该仓库的 Token 账户")

    def upload_file(self, repo: Repository, local_path: Path, target_folder: str) -> Any:
        raise RuntimeError("网页登录账户不用于上传，请添加可访问该仓库的 Token 账户")

    def upload_folder(
        self,
        repo: Repository,
        local_path: Path,
        target_folder: str,
        keep_folder_name: bool = True,
        ignore_patterns: list[str] | None = None,
    ) -> Any:
        raise RuntimeError("网页登录账户不用于上传，请添加可访问该仓库的 Token 账户")


class MultiAccountService:
    """Route repository operations to the verified account that owns each repo."""

    def __init__(
        self,
        services: dict[str, ModelScopeService],
        repositories: dict[str, list[Repository]],
    ):
        self.services = dict(services)
        self.account_repositories = {key: list(value) for key, value in repositories.items()}
        self._routes: dict[tuple[str, str], list[ModelScopeService]] = {}
        for account_id, repos in self.account_repositories.items():
            service = self.services.get(account_id)
            if not service:
                continue
            for repo in repos:
                routes = self._routes.setdefault((repo.repo_type, repo.repo_id), [])
                if service not in routes:
                    routes.append(service)
        self.token = ""

    def list_repositories(self) -> list[Repository]:
        output: dict[tuple[str, str], Repository] = {}
        for repos in self.account_repositories.values():
            for repo in repos:
                output.setdefault((repo.repo_type, repo.repo_id), repo)
        return sorted(output.values(), key=lambda item: (item.repo_type, item.repo_id.lower()))

    def _for(self, repo: Repository, *, for_write: bool = False) -> ModelScopeService:
        services = self._routes.get((repo.repo_type, repo.repo_id), [])
        token_services = [
            service for service in services
            if str(getattr(service, "token", "") or "")
        ]
        if token_services:
            services = token_services
        elif for_write:
            services = []
        if not services:
            action = "write" if for_write else "access"
            raise RuntimeError(f"No verified account can {action} {repo.repo_id}")
        return services[0]

    def list_entries(self, repo: Repository) -> list[RemoteEntry]:
        return self._for(repo).list_entries(repo)

    def get_revision_state(self, repo: Repository) -> str:
        return self._for(repo).get_revision_state(repo)

    def get_download_url(self, repo: Repository, remote_path: str) -> str:
        return self._for(repo).get_download_url(repo, remote_path)

    def get_download_headers(self, repo: Repository, download_url: str) -> dict[str, str]:
        return self._for(repo).get_download_headers(repo, download_url)

    def upload_file_as(self, repo: Repository, local_path: Path, remote_path: str) -> Any:
        return self._for(repo, for_write=True).upload_file_as(repo, local_path, remote_path)


def upload_paths(
    service: ModelScopeService,
    repo: Repository,
    paths: Iterable[Path],
    target_folder: str,
    keep_folder_name: bool,
    on_item: Callable[[Path, bool, str], None] | None = None,
) -> tuple[int, int]:
    ok = failed = 0
    for path in paths:
        try:
            if path.is_dir():
                service.upload_folder(repo, path, target_folder, keep_folder_name)
            elif path.is_file():
                service.upload_file(repo, path, target_folder)
            else:
                raise FileNotFoundError(str(path))
        except Exception as exc:
            failed += 1
            if on_item:
                on_item(path, False, str(exc))
        else:
            ok += 1
            if on_item:
                on_item(path, True, "上传完成")
    return ok, failed
