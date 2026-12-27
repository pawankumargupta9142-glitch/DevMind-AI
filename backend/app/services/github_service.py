import base64
import json as jsonlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlparse

import httpx


class GitHubServiceError(Exception):
    pass


class GitHubConfigurationError(GitHubServiceError):
    pass


class GitHubOAuthError(GitHubServiceError):
    pass


class GitHubInvalidTokenError(GitHubServiceError):
    pass


class GitHubPermissionError(GitHubServiceError):
    pass


class GitHubRateLimitError(GitHubServiceError):
    pass


class GitHubUnavailableError(GitHubServiceError):
    pass


class GitHubResponseError(GitHubServiceError):
    pass


class GitHubConflictError(GitHubServiceError):
    pass


class GitHubResourceNotFoundError(GitHubServiceError):
    pass


class GitHubFileError(GitHubServiceError):
    pass


class GitHubInvalidPathError(GitHubFileError):
    pass


class GitHubUnsupportedFileError(GitHubFileError):
    pass


SUPPORTED_EXTENSIONS = {
    ".py",
    ".java",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".html",
    ".htm",
    ".css",
    ".sql",
}
SUPPORTED_MANIFESTS = {
    "build.gradle",
    "build.gradle.kts",
    "cargo.lock",
    "cargo.toml",
    "composer.json",
    "composer.lock",
    "dockerfile",
    "gemfile",
    "gemfile.lock",
    "go.mod",
    "go.sum",
    "package-lock.json",
    "package.json",
    "pipfile",
    "pipfile.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "pom.xml",
    "pyproject.toml",
    "requirements.txt",
    "settings.gradle",
    "settings.gradle.kts",
    "uv.lock",
    "yarn.lock",
}
MAX_FILE_BYTES = 512 * 1024
MAX_TREE_ENTRIES = 5000
MAX_REPOSITORIES = 1000
MAX_API_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_SUPPORTED_SOURCE_BYTES = 20 * 1024 * 1024
APPROVAL_HISTORY_PAGE_SIZE = 100
APPROVAL_HISTORY_MAX_PAGES = 5
APPROVAL_HISTORY_MAX_COMMITS = (
    APPROVAL_HISTORY_PAGE_SIZE * APPROVAL_HISTORY_MAX_PAGES
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GitHubSettings:
    client_id: str | None
    client_secret: str | None
    redirect_uri: str
    api_base_url: str
    timeout_seconds: float


@dataclass(frozen=True)
class OAuthToken:
    access_token: str
    refresh_token: str | None
    expires_at: datetime | None
    scopes: str


@dataclass(frozen=True)
class GitHubFileContent:
    path: str
    content: str
    sha: str


@dataclass(frozen=True)
class GitHubApprovalCommit:
    sha: str
    parent_shas: tuple[str, ...]
    message: str
    path: str
    blob_sha: str | None


@dataclass(frozen=True)
class GitHubApprovalHistory:
    repository_full_name: str
    branch: str
    path: str
    commits: tuple[GitHubApprovalCommit, ...]
    complete: bool


class GitHubService:
    def __init__(
        self,
        settings: GitHubSettings,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._client = client

    def authorization_url(self, state: str) -> str:
        client_id = self.settings.client_id
        if not client_id or not self.settings.client_secret:
            raise GitHubConfigurationError(
                "GitHub OAuth is not configured. Set GITHUB_CLIENT_ID and "
                "GITHUB_CLIENT_SECRET."
            )
        query = urlencode(
            {
                "client_id": client_id,
                "redirect_uri": self.settings.redirect_uri,
                "scope": "read:user repo",
                "state": state,
            }
        )
        return f"https://github.com/login/oauth/authorize?{query}"

    async def exchange_code(self, code: str) -> OAuthToken:
        payload = await self._request_json(
            "POST",
            "https://github.com/login/oauth/access_token",
            json={
                "client_id": self.settings.client_id,
                "client_secret": self.settings.client_secret,
                "code": code,
                "redirect_uri": self.settings.redirect_uri,
            },
            headers={"Accept": "application/json"},
            oauth=True,
        )
        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise GitHubOAuthError("GitHub did not return an access token")
        expires_in = payload.get("expires_in")
        refresh_token = payload.get("refresh_token")
        return OAuthToken(
            access_token=access_token,
            refresh_token=refresh_token if isinstance(refresh_token, str) else None,
            expires_at=(
                datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))
                if isinstance(expires_in, int) and expires_in > 0
                else None
            ),
            scopes=payload.get("scope", "")
            if isinstance(payload.get("scope", ""), str)
            else "",
        )

    async def refresh_token(self, refresh_token: str) -> OAuthToken:
        if not self.settings.client_id or not self.settings.client_secret:
            raise GitHubConfigurationError("GitHub OAuth is not configured")
        payload = await self._request_json(
            "POST",
            "https://github.com/login/oauth/access_token",
            json={
                "client_id": self.settings.client_id,
                "client_secret": self.settings.client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            headers={"Accept": "application/json"},
            oauth=True,
        )
        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise GitHubOAuthError("GitHub token refresh failed")
        expires_in = payload.get("expires_in")
        new_refresh_token = payload.get("refresh_token")
        return OAuthToken(
            access_token=access_token,
            refresh_token=(
                new_refresh_token if isinstance(new_refresh_token, str) else None
            ),
            expires_at=(
                datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))
                if isinstance(expires_in, int) and expires_in > 0
                else None
            ),
            scopes="",
        )

    async def revoke_token(self, access_token: str) -> None:
        if not self.settings.client_id or not self.settings.client_secret:
            return
        await self._request_json(
            "DELETE",
            f"{self.settings.api_base_url}/applications/"
            f"{quote(self.settings.client_id, safe='')}/grant",
            json={"access_token": access_token},
            auth=(self.settings.client_id, self.settings.client_secret),
        )

    async def get_authenticated_user(self, token: str) -> dict[str, Any]:
        data = await self._api_request("GET", "/user", token)
        if (
            not isinstance(data.get("id"), int)
            or not isinstance(data.get("login"), str)
        ):
            raise GitHubResponseError("GitHub returned invalid user metadata")
        return data

    async def list_repositories(self, token: str) -> list[dict[str, Any]]:
        repositories: list[dict[str, Any]] = []
        for page in range(1, MAX_REPOSITORIES // 100 + 2):
            data = await self._api_request(
                "GET",
                f"/user/repos?per_page=100&page={page}&sort=updated&direction=desc",
                token,
                request_stage="repository_list",
            )
            if not isinstance(data, list) or len(data) > 100:
                raise GitHubResponseError("GitHub returned an invalid repository list")
            repositories.extend(self._validate_repository(item) for item in data)
            if len(repositories) > MAX_REPOSITORIES:
                raise GitHubResponseError(
                    "Repository listing exceeds the configured 1,000-repository limit"
                )
            if len(data) < 100:
                return repositories
        raise GitHubResponseError(
            "Repository listing exceeds the configured 1,000-repository limit"
        )

    async def get_repository(
        self,
        token: str,
        owner: str,
        name: str,
    ) -> dict[str, Any]:
        data = await self._api_request(
            "GET",
            f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}",
            token,
        )
        return self._validate_repository(data)

    async def get_tree(
        self,
        token: str,
        owner: str,
        name: str,
        branch: str,
        *,
        include_manifests: bool = False,
    ) -> list[dict[str, Any]]:
        data = await self._api_request(
            "GET",
            f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}/git/trees/"
            f"{quote(branch, safe='')}?recursive=1",
            token,
        )
        if not isinstance(data, dict) or not isinstance(data.get("tree"), list):
            raise GitHubResponseError("GitHub returned an invalid repository tree")
        if data.get("truncated") or len(data["tree"]) > MAX_TREE_ENTRIES:
            raise GitHubFileError("Repository tree exceeds the indexing limit")

        supported: list[dict[str, Any]] = []
        total_size = 0
        for item in data["tree"]:
            if not isinstance(item, dict):
                raise GitHubResponseError("GitHub returned an invalid tree entry")
            path = item.get("path")
            size = item.get("size")
            supported_path = (
                self.is_analysis_supported_path(path)
                if isinstance(path, str) and include_manifests
                else self.is_supported_path(path)
                if isinstance(path, str)
                else False
            )
            if (
                item.get("type") == "blob"
                and isinstance(path, str)
                and supported_path
                and isinstance(size, int)
                and 0 <= size <= MAX_FILE_BYTES
            ):
                total_size += size
                if total_size > MAX_SUPPORTED_SOURCE_BYTES:
                    raise GitHubFileError(
                        "Supported repository files exceed the size limit"
                    )
                supported.append(
                    {"path": path, "size": size, "sha": item.get("sha")}
                )
            elif (
                item.get("type") == "blob"
                and isinstance(path, str)
                and self.is_safe_path(path)
                and path.rsplit("/", 1)[-1].lower().startswith("readme.")
                and isinstance(size, int)
                and 0 <= size <= MAX_FILE_BYTES
            ):
                total_size += size
                if total_size > MAX_SUPPORTED_SOURCE_BYTES:
                    raise GitHubFileError(
                        "Supported repository files exceed the size limit"
                    )
                supported.append(
                    {"path": path, "size": size, "sha": item.get("sha")}
                )
        return supported

    async def read_file(
        self,
        token: str,
        owner: str,
        name: str,
        path: str,
        *,
        include_manifests: bool = False,
        max_bytes: int = MAX_FILE_BYTES,
        ref: str | None = None,
    ) -> str:
        if not 1 <= max_bytes <= MAX_FILE_BYTES:
            raise ValueError("max_bytes must be within the supported GitHub file limit")
        if not self.is_safe_path(path):
            raise GitHubInvalidPathError("Invalid repository file path")
        supported_path = (
            self.is_analysis_supported_path(path)
            if include_manifests
            else self.is_supported_path(path)
        )
        if not supported_path and (
            path.rsplit("/", 1)[-1].lower() != "readme.md"
        ):
            raise GitHubUnsupportedFileError("File type is not supported")

        encoded_path = quote(path, safe="/")
        contents_path = (
            f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}/contents/"
            f"{encoded_path}"
        )
        if ref is not None:
            contents_path += f"?ref={quote(ref, safe='')}"
        data = await self._api_request(
            "GET",
            contents_path,
            token,
            request_stage="contents_read",
        )
        if not isinstance(data, dict) or data.get("type") != "file":
            raise GitHubFileError("Requested path is not a file")
        return self._decode_file_data(data, max_bytes=max_bytes)

    async def get_file(
        self,
        token: str,
        owner: str,
        name: str,
        path: str,
        *,
        include_manifests: bool = False,
        max_bytes: int = MAX_FILE_BYTES,
        ref: str | None = None,
    ) -> GitHubFileContent:
        if not 1 <= max_bytes <= MAX_FILE_BYTES:
            raise ValueError("max_bytes must be within the supported GitHub file limit")
        if not self.is_safe_path(path):
            raise GitHubInvalidPathError("Invalid repository file path")
        supported_path = (
            self.is_analysis_supported_path(path)
            if include_manifests
            else self.is_supported_path(path)
        )
        if not supported_path and path.rsplit("/", 1)[-1].lower() != "readme.md":
            raise GitHubUnsupportedFileError("File type is not supported")

        encoded_path = quote(path, safe="/")
        contents_path = (
            f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}/contents/"
            f"{encoded_path}"
        )
        if ref is not None:
            contents_path += f"?ref={quote(ref, safe='')}"
        data = await self._api_request(
            "GET",
            contents_path,
            token,
            request_stage="contents_read",
        )
        if not isinstance(data, dict) or data.get("type") != "file":
            raise GitHubFileError("Requested path is not a file")
        sha = data.get("sha")
        if not isinstance(sha, str) or re.fullmatch(r"[0-9a-fA-F]{40}", sha) is None:
            raise GitHubResponseError("GitHub returned an invalid file SHA")
        return GitHubFileContent(
            path=path,
            content=self._decode_file_data(data, max_bytes=max_bytes),
            sha=sha,
        )

    async def get_branch_head_sha(
        self,
        token: str,
        owner: str,
        name: str,
        branch: str,
    ) -> str:
        if not self.is_safe_path(branch) or len(branch) > 255:
            raise GitHubInvalidPathError("Invalid repository branch")
        reference = quote(f"heads/{branch}", safe="/")
        data = await self._api_request(
            "GET",
            f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}/git/ref/"
            f"{reference}",
            token,
            request_stage="approval_parent_read",
        )
        object_data = data.get("object") if isinstance(data, dict) else None
        sha = object_data.get("sha") if isinstance(object_data, dict) else None
        if not isinstance(sha, str) or re.fullmatch(r"[0-9a-fA-F]{40}", sha) is None:
            raise GitHubResponseError("GitHub returned an invalid branch commit SHA")
        return sha.lower()

    async def get_approval_commit_history(
        self,
        token: str,
        owner: str,
        name: str,
        *,
        branch: str,
        path: str,
        marker: str,
        max_pages: int = APPROVAL_HISTORY_MAX_PAGES,
        max_commits: int = APPROVAL_HISTORY_MAX_COMMITS,
    ) -> GitHubApprovalHistory:
        if not self.is_safe_path(branch) or len(branch) > 255:
            raise GitHubInvalidPathError("Invalid repository branch")
        if not self.is_safe_path(path) or not self.is_supported_path(path):
            raise GitHubInvalidPathError("Invalid repository file path")
        if (
            not marker
            or len(marker) > 36
            or max_pages != APPROVAL_HISTORY_MAX_PAGES
            or max_commits != APPROVAL_HISTORY_MAX_COMMITS
        ):
            raise ValueError("Invalid approval history lookup parameters")

        endpoint = (
            f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}/commits"
        )
        query_values = {
            "sha": branch,
            "path": path,
            "per_page": str(APPROVAL_HISTORY_PAGE_SIZE),
        }
        query = urlencode({**query_values, "page": 1})
        current_url = f"{self.settings.api_base_url}{endpoint}?{query}"
        expected_path = urlparse(
            f"{self.settings.api_base_url}{endpoint}"
        ).path
        matching_shas: list[str] = []
        complete = False
        total_commits = 0
        visited_urls: set[str] = set()
        visited_pages: set[int] = set()
        page = 1
        last_page_seen: int | None = None
        for page_count in range(1, max_pages + 1):
            page_url = self._validate_approval_history_url(
                current_url,
                expected_path=expected_path,
                expected_query=query_values,
                expected_page=page,
            )
            if page_url in visited_urls or page in visited_pages:
                raise GitHubResponseError("GitHub pagination repeated a history page")
            visited_urls.add(page_url)
            visited_pages.add(page)
            history, response_headers = await self._request_json(
                "GET",
                page_url,
                headers=self._api_headers(token),
                request_stage="approval_history_read",
                include_headers=True,
            )
            if not isinstance(history, list):
                raise GitHubResponseError("GitHub returned invalid commit history")
            if len(history) > APPROVAL_HISTORY_PAGE_SIZE:
                raise GitHubResponseError("GitHub returned an oversized history page")
            total_commits += len(history)
            if total_commits > max_commits:
                raise GitHubResponseError("GitHub history exceeded the lookup limit")
            for item in history:
                if not isinstance(item, dict):
                    raise GitHubResponseError("GitHub returned invalid commit history")
                sha = item.get("sha")
                commit = item.get("commit")
                message = commit.get("message") if isinstance(commit, dict) else None
                if (
                    not isinstance(sha, str)
                    or re.fullmatch(r"[0-9a-fA-F]{40}", sha) is None
                    or not isinstance(message, str)
                ):
                    raise GitHubResponseError("GitHub returned invalid commit history")
                if f"DevMind-Approval: {marker}" in message.splitlines():
                    matching_shas.append(sha.lower())
            if len(matching_shas) > 1:
                break

            next_url, last_page = self._next_approval_history_url(
                response_headers.get("link"),
                current_url=page_url,
                expected_path=expected_path,
                expected_query=query_values,
                current_page=page,
                visited_urls=visited_urls,
                visited_pages=visited_pages,
            )
            if last_page is not None:
                if last_page_seen is not None and last_page != last_page_seen:
                    raise GitHubResponseError(
                        "GitHub returned conflicting approval history pagination"
                    )
                last_page_seen = last_page
            if next_url is None:
                if last_page_seen == page or (
                    last_page_seen is None
                    and len(history) < APPROVAL_HISTORY_PAGE_SIZE
                ):
                    complete = True
                break
            if page_count == max_pages:
                break
            current_url = next_url
            page += 1

        if total_commits > max_commits:
            raise GitHubResponseError("GitHub history exceeded the lookup limit")

        if len(matching_shas) > 1:
            return GitHubApprovalHistory(
                repository_full_name=f"{owner}/{name}",
                branch=branch,
                path=path,
                commits=(),
                complete=complete,
            )

        commits: list[GitHubApprovalCommit] = []
        for sha in matching_shas:
            details = await self._api_request(
                "GET",
                f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}/commits/"
                f"{quote(sha, safe='')}",
                token,
                request_stage="approval_commit_detail_read",
            )
            if not isinstance(details, dict):
                raise GitHubResponseError("GitHub returned invalid commit details")
            detail_sha = details.get("sha")
            commit_data = details.get("commit")
            message = (
                commit_data.get("message")
                if isinstance(commit_data, dict)
                else None
            )
            parents_data = details.get("parents")
            files_data = details.get("files")
            if (
                not isinstance(detail_sha, str)
                or detail_sha.lower() != sha
                or not isinstance(message, str)
                or f"DevMind-Approval: {marker}" not in message.splitlines()
                or not isinstance(parents_data, list)
                or not isinstance(files_data, list)
            ):
                raise GitHubResponseError("GitHub returned incomplete commit details")
            parent_shas: list[str] = []
            for parent in parents_data:
                parent_sha = parent.get("sha") if isinstance(parent, dict) else None
                if (
                    not isinstance(parent_sha, str)
                    or re.fullmatch(r"[0-9a-fA-F]{40}", parent_sha) is None
                ):
                    raise GitHubResponseError("GitHub returned invalid commit parents")
                parent_shas.append(parent_sha.lower())
            matching_files = [
                file_entry
                for file_entry in files_data
                if isinstance(file_entry, dict)
                and file_entry.get("filename") == path
            ]
            if len(matching_files) != 1:
                raise GitHubResponseError("GitHub commit file details are incomplete")
            blob_sha = matching_files[0].get("sha")
            if blob_sha is not None and (
                not isinstance(blob_sha, str)
                or re.fullmatch(r"[0-9a-fA-F]{40}", blob_sha) is None
            ):
                raise GitHubResponseError("GitHub returned an invalid file blob SHA")
            commits.append(
                GitHubApprovalCommit(
                    sha=sha,
                    parent_shas=tuple(parent_shas),
                    message=message,
                    path=path,
                    blob_sha=blob_sha.lower() if isinstance(blob_sha, str) else None,
                )
            )
        return GitHubApprovalHistory(
            repository_full_name=f"{owner}/{name}",
            branch=branch,
            path=path,
            commits=tuple(commits),
            complete=complete,
        )

    def _validate_approval_history_url(
        self,
        candidate_url: str,
        *,
        expected_path: str,
        expected_query: dict[str, str],
        expected_page: int | None,
    ) -> str:
        try:
            parsed = urlparse(candidate_url)
            expected_origin = urlparse(self.settings.api_base_url)
            query_items = parse_qsl(parsed.query, keep_blank_values=True)
            query = dict(query_items)
            page_number = int(query.get("page", ""))
            port = parsed.port
            expected_port = expected_origin.port
        except ValueError as exc:
            raise GitHubResponseError(
                "GitHub returned malformed approval history pagination"
            ) from exc

        actual_origin = (
            parsed.scheme.lower(),
            parsed.hostname.lower() if parsed.hostname else None,
            port or (443 if parsed.scheme.lower() == "https" else 80),
        )
        configured_origin = (
            expected_origin.scheme.lower(),
            expected_origin.hostname.lower()
            if expected_origin.hostname
            else None,
            expected_port
            or (443 if expected_origin.scheme.lower() == "https" else 80),
        )
        if (
            parsed.scheme.lower() not in {"https", "http"}
            or not parsed.hostname
            or actual_origin != configured_origin
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or parsed.path != expected_path
            or len(query_items) != len(query)
            or set(query) != set(expected_query) | {"page"}
            or any(query.get(key) != value for key, value in expected_query.items())
            or page_number < 1
            or (
                expected_page is not None
                and page_number != expected_page
            )
            or port is not None and not 1 <= port <= 65535
        ):
            raise GitHubResponseError(
                "GitHub returned unexpected approval history pagination"
            )
        return parsed.geturl()

    def _next_approval_history_url(
        self,
        link_header: str | None,
        *,
        current_url: str,
        expected_path: str,
        expected_query: dict[str, str],
        current_page: int,
        visited_urls: set[str],
        visited_pages: set[int],
    ) -> tuple[str | None, int | None]:
        links = self._parse_link_header(link_header)
        next_links: list[tuple[str, int]] = []
        last_pages: set[int] = set()
        for target, relations in links:
            absolute_url = urljoin(current_url, target)
            validated_url = self._validate_approval_history_url(
                absolute_url,
                expected_path=expected_path,
                expected_query=expected_query,
                expected_page=None,
            )
            target_page = int(
                dict(
                    parse_qsl(
                        urlparse(validated_url).query,
                        keep_blank_values=True,
                    )
                )["page"]
            )
            if "next" in relations:
                if target_page != current_page + 1:
                    raise GitHubResponseError(
                        "GitHub returned an unexpected next history page"
                    )
                next_links.append((validated_url, target_page))
            if "last" in relations:
                last_pages.add(target_page)
        if len(next_links) > 1:
            raise GitHubResponseError(
                "GitHub returned ambiguous approval history pagination"
            )
        if len(last_pages) > 1:
            raise GitHubResponseError(
                "GitHub returned ambiguous final approval history page"
            )
        last_page = next(iter(last_pages), None)
        if last_page is not None and last_page < current_page:
            raise GitHubResponseError(
                "GitHub returned an invalid final approval history page"
            )
        if not next_links:
            return None, last_page
        parsed_next, next_page = next_links[0]
        if last_page is not None and next_page > last_page:
            raise GitHubResponseError(
                "GitHub returned pagination beyond the final history page"
            )
        if parsed_next in visited_urls or next_page in visited_pages:
            raise GitHubResponseError("GitHub pagination repeated a history page")
        return parsed_next, last_page

    @staticmethod
    def _parse_link_header(
        link_header: str | None,
    ) -> list[tuple[str, set[str]]]:
        if link_header is None:
            return []
        if not link_header.strip():
            raise GitHubResponseError("GitHub returned malformed pagination links")

        segments: list[str] = []
        segment_start = 0
        in_angle = False
        in_quote = False
        escaped = False
        for index, character in enumerate(link_header):
            if escaped:
                escaped = False
                continue
            if in_quote and character == "\\":
                escaped = True
                continue
            if character == '"' and not in_angle:
                in_quote = not in_quote
            elif not in_quote and character == "<":
                if in_angle:
                    raise GitHubResponseError(
                        "GitHub returned malformed pagination links"
                    )
                in_angle = True
            elif not in_quote and character == ">":
                if not in_angle:
                    raise GitHubResponseError(
                        "GitHub returned malformed pagination links"
                    )
                in_angle = False
            elif character == "," and not in_quote and not in_angle:
                segments.append(link_header[segment_start:index].strip())
                segment_start = index + 1
        if in_angle or in_quote or escaped:
            raise GitHubResponseError("GitHub returned malformed pagination links")
        segments.append(link_header[segment_start:].strip())

        parsed_links: list[tuple[str, set[str]]] = []
        for segment in segments:
            match = re.fullmatch(r"<([^<>]+)>\s*(.*)", segment)
            if match is None:
                raise GitHubResponseError(
                    "GitHub returned malformed pagination links"
                )
            target, parameter_text = match.groups()
            relations: set[str] = set()
            if parameter_text:
                parameter_text = parameter_text.strip()
                if not parameter_text.startswith(";"):
                    raise GitHubResponseError(
                        "GitHub returned malformed pagination links"
                    )
                parameters: list[str] = []
                parameter_start = 1
                in_parameter_quote = False
                escaped_parameter_character = False
                for index, character in enumerate(parameter_text[1:], start=1):
                    if escaped_parameter_character:
                        escaped_parameter_character = False
                        continue
                    if in_parameter_quote and character == "\\":
                        escaped_parameter_character = True
                        continue
                    if character == '"':
                        in_parameter_quote = not in_parameter_quote
                    elif character == ";" and not in_parameter_quote:
                        parameters.append(
                            parameter_text[parameter_start:index].strip()
                        )
                        parameter_start = index + 1
                if in_parameter_quote or escaped_parameter_character:
                    raise GitHubResponseError(
                        "GitHub returned malformed pagination links"
                    )
                parameters.append(parameter_text[parameter_start:].strip())
                for parameter in parameters:
                    parameter_match = re.fullmatch(
                        r"\s*([A-Za-z][A-Za-z0-9_-]*)\s*=\s*"
                        r'(?:"((?:[^"\\]|\\.)*)"|([^\s;]+))\s*',
                        parameter,
                    )
                    if parameter_match is None:
                        raise GitHubResponseError(
                            "GitHub returned malformed pagination links"
                        )
                    key = parameter_match.group(1).lower()
                    if key == "rel":
                        relation_value = (
                            parameter_match.group(2).replace('\\"', '"').replace(
                                "\\\\", "\\"
                            )
                            if parameter_match.group(2) is not None
                            else parameter_match.group(3)
                        )
                        if not relation_value or relations:
                            raise GitHubResponseError(
                                "GitHub returned malformed pagination links"
                            )
                        relations.update(relation_value.lower().split())
            if not relations:
                raise GitHubResponseError(
                    "GitHub returned pagination links without a relation"
                )
            parsed_links.append((target, relations))
        return parsed_links

    async def update_file(
        self,
        token: str,
        owner: str,
        name: str,
        path: str,
        content: str,
        *,
        sha: str,
        message: str,
        branch: str,
    ) -> str:
        if not self.is_safe_path(path) or not self.is_supported_path(path):
            raise GitHubInvalidPathError("Invalid repository file path")
        if (
            not isinstance(sha, str)
            or re.fullmatch(r"[0-9a-fA-F]{40}", sha) is None
        ):
            raise GitHubResponseError("A valid current file SHA is required")
        encoded_content = content.encode("utf-8")
        if len(encoded_content) > MAX_FILE_BYTES:
            raise GitHubFileError("Updated file exceeds the allowed size")
        if (
            not message.strip()
            or len(message) > 200
            or not self.is_safe_path(branch)
            or len(branch) > 255
        ):
            raise GitHubResponseError("Invalid GitHub file update metadata")

        encoded_path = quote(path, safe="/")
        data = await self._request_json(
            "PUT",
            f"{self.settings.api_base_url}/repos/{quote(owner, safe='')}/"
            f"{quote(name, safe='')}/contents/{encoded_path}",
            headers=self._api_headers(token),
            json={
                "message": message.strip(),
                "content": base64.b64encode(encoded_content).decode("ascii"),
                "sha": sha,
                "branch": branch,
            },
            request_stage="contents_update",
        )
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("commit"), dict)
            or not isinstance(data["commit"].get("sha"), str)
            or re.fullmatch(r"[0-9a-fA-F]{40}", data["commit"]["sha"]) is None
        ):
            raise GitHubResponseError("GitHub returned an invalid file update response")
        return data["commit"]["sha"]

    async def read_readme(
        self,
        token: str,
        owner: str,
        name: str,
    ) -> tuple[str, str]:
        data = await self._api_request(
            "GET",
            f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}/readme",
            token,
        )
        if not isinstance(data, dict) or data.get("type") != "file":
            raise GitHubFileError("Repository README is not a file")
        path = data.get("path")
        if not isinstance(path, str) or not self.is_safe_path(path):
            raise GitHubInvalidPathError("GitHub returned an invalid README path")
        return path, self._decode_file_data(data)

    @staticmethod
    def _decode_file_data(
        data: dict[str, Any],
        *,
        max_bytes: int = MAX_FILE_BYTES,
    ) -> str:
        size = data.get("size")
        content = data.get("content")
        if (
            not isinstance(size, int)
            or size < 0
            or size > max_bytes
            or not isinstance(content, str)
        ):
            raise GitHubFileError("File exceeds the allowed size")
        try:
            decoded = base64.b64decode("".join(content.split()), validate=True)
            text = decoded.decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise GitHubFileError("File is binary or is not valid UTF-8") from exc
        if len(decoded) > max_bytes or b"\x00" in decoded:
            raise GitHubFileError("File is binary or exceeds the allowed size")
        return text

    @staticmethod
    def is_safe_path(path: str) -> bool:
        if not path or path.startswith(("/", "\\")) or "\x00" in path:
            return False
        normalized = path.replace("\\", "/")
        return all(part not in {"", ".", ".."} for part in normalized.split("/"))

    @classmethod
    def is_supported_path(cls, path: str) -> bool:
        if not cls.is_safe_path(path):
            return False
        filename = path.rsplit("/", 1)[-1]
        extension = f".{filename.rsplit('.', 1)[-1].lower()}" if "." in filename else ""
        return extension in SUPPORTED_EXTENSIONS

    @classmethod
    def is_analysis_supported_path(cls, path: str) -> bool:
        return cls.is_supported_path(path) or (
            cls.is_safe_path(path)
            and cls.is_dependency_manifest(path.rsplit("/", 1)[-1])
        )

    @staticmethod
    def is_dependency_manifest(filename: str) -> bool:
        return filename.lower() in SUPPORTED_MANIFESTS

    @staticmethod
    def _validate_repository(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise GitHubResponseError("GitHub returned invalid repository metadata")
        required = ("id", "name", "full_name", "html_url", "default_branch")
        if (
            not isinstance(data.get("id"), int)
            or data["id"] <= 0
            or not all(isinstance(data.get(key), str) for key in required[1:])
            or not isinstance(data.get("private"), bool)
        ):
            raise GitHubResponseError("GitHub returned invalid repository metadata")
        if data["full_name"].count("/") != 1:
            raise GitHubResponseError("GitHub returned an invalid repository name")
        owner, repository_name = data["full_name"].split("/", 1)
        if (
            not owner
            or owner in {".", ".."}
            or not repository_name
            or repository_name in {".", ".."}
            or len(data["full_name"]) > 300
            or len(data["name"]) > 200
            or len(data["default_branch"]) > 255
            or not GitHubService.is_safe_path(data["default_branch"])
        ):
            raise GitHubResponseError("GitHub returned an invalid repository name")
        html_url = urlparse(data["html_url"])
        if html_url.scheme != "https" or not html_url.netloc:
            raise GitHubResponseError("GitHub returned an invalid repository URL")
        if data.get("description") is not None and not isinstance(
            data["description"], str
        ):
            raise GitHubResponseError("GitHub returned invalid repository metadata")
        if data.get("language") is not None and not isinstance(data["language"], str):
            raise GitHubResponseError("GitHub returned invalid repository metadata")
        updated_at = data.get("updated_at")
        if updated_at is not None:
            if not isinstance(updated_at, str):
                raise GitHubResponseError("GitHub returned invalid repository metadata")
            try:
                datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise GitHubResponseError(
                    "GitHub returned invalid repository metadata"
                ) from exc
        return data

    async def _api_request(
        self,
        method: str,
        path: str,
        token: str,
        *,
        json: dict[str, Any] | None = None,
        request_stage: str = "github_api",
        include_headers: bool = False,
    ) -> Any:
        return await self._request_json(
            method,
            f"{self.settings.api_base_url}{path}",
            json=json,
            headers=self._api_headers(token),
            request_stage=request_stage,
            include_headers=include_headers,
        )

    @staticmethod
    def _api_headers(token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "DevMind-AI",
        }

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        auth: tuple[str, str] | None = None,
        oauth: bool = False,
        request_stage: str = "github_api",
        include_headers: bool = False,
    ) -> Any:
        async def send(client: httpx.AsyncClient) -> tuple[int, dict[str, str], bytes]:
            async with client.stream(
                method,
                url,
                json=json,
                headers=headers,
                auth=auth,
            ) as response:
                response_headers = {
                    key.lower(): value for key, value in response.headers.items()
                }
                content_length = response_headers.get("content-length")
                if content_length and content_length.isdigit():
                    if int(content_length) > MAX_API_RESPONSE_BYTES:
                        raise GitHubResponseError(
                            "GitHub response exceeds the allowed size"
                        )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_API_RESPONSE_BYTES:
                        raise GitHubResponseError(
                            "GitHub response exceeds the allowed size"
                        )
                return response.status_code, response_headers, bytes(body)

        try:
            if self._client is not None:
                status_code, response_headers, body = await send(self._client)
            else:
                async with httpx.AsyncClient(
                    timeout=self.settings.timeout_seconds
                ) as client:
                    status_code, response_headers, body = await send(client)
        except httpx.TimeoutException as exc:
            raise GitHubUnavailableError("GitHub request timed out") from exc
        except httpx.RequestError as exc:
            raise GitHubUnavailableError("GitHub could not be reached") from exc

        if status_code in {403, 429} and (
            status_code == 429
            or response_headers.get("x-ratelimit-remaining") == "0"
            or "retry-after" in response_headers
        ):
            logger.warning(
                "GitHub API request failed: stage=%s status=%d error_type=%s",
                request_stage,
                status_code,
                GitHubRateLimitError.__name__,
            )
            raise GitHubRateLimitError("GitHub API rate limit was reached")
        if status_code == 401:
            logger.warning(
                "GitHub API request failed: stage=%s status=%d error_type=%s",
                request_stage,
                status_code,
                GitHubInvalidTokenError.__name__,
            )
            raise GitHubInvalidTokenError("GitHub authorization is invalid")
        if status_code == 403:
            logger.warning(
                "GitHub API request failed: stage=%s status=%d error_type=%s",
                request_stage,
                status_code,
                GitHubPermissionError.__name__,
            )
            raise GitHubPermissionError(
                "GitHub denied this operation; check repository permissions"
            )
        if status_code == 404:
            logger.warning(
                "GitHub API request failed: stage=%s status=%d error_type=%s",
                request_stage,
                status_code,
                GitHubResourceNotFoundError.__name__,
            )
            raise GitHubResourceNotFoundError("GitHub resource was not found")
        if status_code == 409:
            logger.warning(
                "GitHub API request failed: stage=%s status=%d error_type=%s",
                request_stage,
                status_code,
                GitHubConflictError.__name__,
            )
            raise GitHubConflictError("GitHub rejected the update due to a conflict")
        if status_code >= 400:
            if oauth and status_code in {400, 422}:
                raise GitHubOAuthError("GitHub OAuth authorization failed")
            if status_code >= 500:
                raise GitHubUnavailableError("GitHub is temporarily unavailable")
            logger.warning(
                "GitHub API request failed: stage=%s status=%d error_type=%s",
                request_stage,
                status_code,
                GitHubResponseError.__name__,
            )
            raise GitHubResponseError(
                f"GitHub returned HTTP {status_code}"
            )
        if status_code == 204:
            result: Any = {}
            return (result, response_headers) if include_headers else result
        try:
            result = jsonlib.loads(body)
        except (jsonlib.JSONDecodeError, UnicodeDecodeError) as exc:
            raise GitHubResponseError("GitHub returned invalid JSON") from exc
        if not isinstance(result, (dict, list)):
            raise GitHubResponseError("GitHub returned an invalid response")
        if oauth and isinstance(result, dict) and result.get("error"):
            raise GitHubOAuthError("GitHub OAuth authorization failed")
        return (result, response_headers) if include_headers else result
