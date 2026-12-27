import asyncio
import httpx
import pytest

from app.services.github_service import (
    GitHubServiceError,
    GitHubService,
    GitHubSettings,
)


def _service(handler):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://api.github.test",
    )
    service = GitHubService(
        GitHubSettings(
            client_id=None,
            client_secret=None,
            redirect_uri="https://app.test/callback",
            api_base_url="https://api.github.test",
            timeout_seconds=2,
        ),
        client=client,
    )
    return client, service


def test_branch_head_and_approval_history_are_read_only_and_exact() -> None:
    marker = "12345678-1234-1234-1234-123456789abc"
    requested: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append((request.method, request.url.path + "?" + request.url.query.decode()))
        if request.url.path.endswith("/git/ref/heads/main"):
            return httpx.Response(
                200,
                json={"object": {"sha": "c" * 40}},
            )
        if request.url.path.endswith("/commits"):
            assert request.url.params["sha"] == "main"
            assert request.url.params["path"] == "src/main.py"
            assert request.url.params["per_page"] == "100"
            return httpx.Response(
                200,
                json=[
                    {
                        "sha": "d" * 40,
                        "commit": {
                            "message": f"Apply change\n\nDevMind-Approval: {marker}"
                        },
                    }
                ],
            )
        if request.url.path.endswith(f"/commits/{'d' * 40}"):
            return httpx.Response(
                200,
                json={
                    "sha": "d" * 40,
                    "commit": {
                        "message": f"Apply change\n\nDevMind-Approval: {marker}"
                    },
                    "parents": [{"sha": "c" * 40}],
                    "files": [
                        {"filename": "src/main.py", "sha": "e" * 40}
                    ],
                },
            )
        return httpx.Response(500)

    async def verify() -> None:
        client, service = _service(handler)
        try:
            branch_sha = await service.get_branch_head_sha(
                "mock-token",
                "example",
                "repo",
                "main",
            )
            history = await service.get_approval_commit_history(
                "mock-token",
                "example",
                "repo",
                branch="main",
                path="src/main.py",
                marker=marker,
            )
        finally:
            await client.aclose()
        assert branch_sha == "c" * 40
        assert history.complete
        assert history.repository_full_name == "example/repo"
        assert history.branch == "main"
        assert history.path == "src/main.py"
        assert len(history.commits) == 1
        assert history.commits[0].sha == "d" * 40
        assert history.commits[0].parent_shas == ("c" * 40,)
        assert history.commits[0].path == "src/main.py"
        assert history.commits[0].blob_sha == "e" * 40
        assert all(method == "GET" for method, _ in requested)

    asyncio.run(verify())


def test_approval_history_reports_truncated_window_as_incomplete() -> None:
    items = [
        {
            "sha": f"{number:040x}",
            "commit": {"message": "Unrelated change"},
        }
        for number in range(100)
    ]

    async def verify() -> None:
        client, service = _service(
            lambda request: httpx.Response(200, json=items)
        )
        try:
            history = await service.get_approval_commit_history(
                "mock-token",
                "example",
                "repo",
                branch="main",
                path="src/main.py",
                marker="12345678-1234-1234-1234-123456789abc",
            )
        finally:
            await client.aclose()
        assert not history.complete
        assert history.commits == ()
        assert history.repository_full_name == "example/repo"

    asyncio.run(verify())


def test_approval_history_follows_later_page_for_marker() -> None:
    marker = "12345678-1234-1234-1234-123456789abc"
    requested_pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/commits"):
            page = request.url.params["page"]
            requested_pages.append(page)
            if page == "1":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "sha": "a" * 40,
                            "commit": {"message": "Short first page"},
                        }
                    ],
                    headers={
                        "Link": (
                            '<https://api.github.test/repos/example/repo/commits'
                            '?sha=main&path=src%2Fmain.py&per_page=100&page=2>; '
                            'rel="next"'
                        )
                    },
                )
            if page == "2":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "sha": "d" * 40,
                            "commit": {"message": f"DevMind-Approval: {marker}"},
                        }
                    ],
                )
        if request.url.path.endswith(f"/commits/{'d' * 40}"):
            return httpx.Response(
                200,
                json={
                    "sha": "d" * 40,
                    "commit": {"message": f"DevMind-Approval: {marker}"},
                    "parents": [{"sha": "c" * 40}],
                    "files": [{"filename": "src/main.py", "sha": "e" * 40}],
                },
            )
        return httpx.Response(500)

    async def verify() -> None:
        client, service = _service(handler)
        try:
            history = await service.get_approval_commit_history(
                "mock-token",
                "example",
                "repo",
                branch="main",
                path="src/main.py",
                marker=marker,
            )
        finally:
            await client.aclose()
        assert history.complete
        assert [commit.sha for commit in history.commits] == ["d" * 40]
        assert requested_pages == ["1", "2"]

    asyncio.run(verify())


def test_approval_history_handles_multiple_pagination_links() -> None:
    requested_pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/commits"):
            page = request.url.params["page"]
            requested_pages.append(page)
            if page == "1":
                return httpx.Response(
                    200,
                    json=[],
                    headers={
                        "Link": (
                            '<https://api.github.test/repos/example/repo/commits'
                            '?sha=main&path=src%2Fmain.py&per_page=100&page=2>; '
                            'rel="next", '
                            '<https://api.github.test/repos/example/repo/commits'
                            '?sha=main&path=src%2Fmain.py&per_page=100&page=3>; '
                            'rel="last"'
                        )
                    },
                )
            if page == "2":
                return httpx.Response(
                    200,
                    json=[],
                    headers={
                        "Link": (
                            '<https://api.github.test/repos/example/repo/commits'
                            '?sha=main&path=src%2Fmain.py&per_page=100&page=3>; '
                            'rel="next", '
                            '<https://api.github.test/repos/example/repo/commits'
                            '?sha=main&path=src%2Fmain.py&per_page=100&page=3>; '
                            'rel="last"'
                        )
                    },
                )
            return httpx.Response(200, json=[])
        return httpx.Response(500)

    async def verify() -> None:
        client, service = _service(handler)
        try:
            history = await service.get_approval_commit_history(
                "mock-token",
                "example",
                "repo",
                branch="main",
                path="src/main.py",
                marker="12345678-1234-1234-1234-123456789abc",
            )
        finally:
            await client.aclose()
        assert history.complete
        assert requested_pages == ["1", "2", "3"]

    asyncio.run(verify())


def test_approval_history_stays_incomplete_when_declared_pages_are_missing() -> None:
    requested_pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params["page"]
        requested_pages.append(page)
        if page == "1":
            return httpx.Response(
                200,
                json=[],
                headers={
                    "Link": (
                        '<https://api.github.test/repos/example/repo/commits'
                        '?sha=main&path=src%2Fmain.py&per_page=100&page=2>; '
                        'rel="next", '
                        '<https://api.github.test/repos/example/repo/commits'
                        '?sha=main&path=src%2Fmain.py&per_page=100&page=3>; '
                        'rel="last"'
                    )
                },
            )
        return httpx.Response(200, json=[])

    async def verify() -> None:
        client, service = _service(handler)
        try:
            history = await service.get_approval_commit_history(
                "mock-token",
                "example",
                "repo",
                branch="main",
                path="src/main.py",
                marker="12345678-1234-1234-1234-123456789abc",
            )
        finally:
            await client.aclose()
        assert requested_pages == ["1", "2"]
        assert not history.complete
        assert history.commits == ()

    asyncio.run(verify())


@pytest.mark.parametrize(
    "link_header",
    [
        '<https://outside.example/repos/example/repo/commits?sha=main&path=src%2Fmain.py&per_page=100&page=2>; rel="next"',
        '<https://api.github.test/repos/example/other/commits?sha=main&path=src%2Fmain.py&per_page=100&page=2>; rel="next"',
        '<https://api.github.test/repos/example/repo/commits?sha=main&path=src%2Fmain.py&per_page=100&page=2; rel="next"',
        '<https://api.github.test/repos/example/repo/commits?sha=main&path=src%2Fmain.py&per_page=100&page=1>; rel="next"',
        (
            '<https://api.github.test/repos/example/repo/commits?sha=main&path=src%2Fmain.py&per_page=100&page=2>; rel="next", '
            '<https://api.github.test/repos/example/repo/commits?sha=main&path=src%2Fmain.py&per_page=100&page=2>; rel="next"'
        ),
    ],
    ids=[
        "external-origin",
        "wrong-repository",
        "malformed-header",
        "repeated-page-loop",
        "duplicate-next-links",
    ],
)
def test_approval_history_rejects_unsafe_or_malformed_next_links(
    link_header: str,
) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.query.decode())
        return httpx.Response(
            200,
            json=[],
            headers={"Link": link_header},
        )

    async def verify() -> None:
        client, service = _service(handler)
        try:
            with pytest.raises(GitHubServiceError):
                await service.get_approval_commit_history(
                    "mock-token",
                    "example",
                    "repo",
                    branch="main",
                    path="src/main.py",
                    marker="12345678-1234-1234-1234-123456789abc",
                )
        finally:
            await client.aclose()
        assert len(requests) == 1

    asyncio.run(verify())


def test_approval_history_stops_at_page_and_commit_limits() -> None:
    requested_pages: list[str] = []
    full_page = [
        {
            "sha": f"{number:040x}",
            "commit": {"message": "Unrelated change"},
        }
        for number in range(100)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/commits"):
            page = request.url.params["page"]
            requested_pages.append(page)
            return httpx.Response(
                200,
                json=full_page,
                headers={
                    "Link": (
                        f'<https://api.github.test/repos/example/repo/commits'
                        f'?sha=main&path=src%2Fmain.py&per_page=100&page={int(page) + 1}>; '
                        'rel="next"'
                    )
                },
            )
        return httpx.Response(500)

    async def verify() -> None:
        client, service = _service(handler)
        try:
            history = await service.get_approval_commit_history(
                "mock-token",
                "example",
                "repo",
                branch="main",
                path="src/main.py",
                marker="12345678-1234-1234-1234-123456789abc",
            )
        finally:
            await client.aclose()
        assert requested_pages == ["1", "2", "3", "4", "5"]
        assert len(requested_pages) <= 5
        assert not history.complete
        assert history.commits == ()

    asyncio.run(verify())


def test_approval_history_refuses_ambiguous_marker_results() -> None:
    marker = "12345678-1234-1234-1234-123456789abc"
    history_data = [
        {
            "sha": f"{number:040x}",
            "commit": {"message": f"DevMind-Approval: {marker}"},
        }
        for number in (10, 11)
    ]

    async def verify() -> None:
        client, service = _service(
            lambda request: httpx.Response(200, json=history_data)
        )
        try:
            history = await service.get_approval_commit_history(
                "mock-token",
                "example",
                "repo",
                branch="main",
                path="src/main.py",
                marker=marker,
            )
        finally:
            await client.aclose()
        assert not history.complete
        assert history.commits == ()

    asyncio.run(verify())


def test_approval_history_api_failure_is_explicit_and_read_only() -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(503, json={"message": "unavailable"})

    async def verify() -> None:
        client, service = _service(handler)
        try:
            with pytest.raises(GitHubServiceError):
                await service.get_approval_commit_history(
                    "mock-token",
                    "example",
                    "repo",
                    branch="main",
                    path="src/main.py",
                    marker="12345678-1234-1234-1234-123456789abc",
                )
        finally:
            await client.aclose()
        assert methods == ["GET"]

    asyncio.run(verify())
