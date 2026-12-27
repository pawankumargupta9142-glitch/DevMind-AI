import pytest

from app import production_server
from app.production_server import trusted_proxy_ip


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        " ",
        "*",
        "0.0.0.0/0",
        "127.0.0.1,172.20.0.2",
        "2001:db8::1",
        "not-an-ip",
    ],
)
def test_trusted_proxy_ip_rejects_unbounded_or_invalid_values(value: str | None) -> None:
    with pytest.raises(ValueError, match="FORWARDED_ALLOW_IPS"):
        trusted_proxy_ip(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("172.30.40.2", "172.30.40.2"),
        (" 172.30.40.2 ", "172.30.40.2"),
    ],
)
def test_trusted_proxy_ip_accepts_one_ipv4_address(value: str, expected: str) -> None:
    assert trusted_proxy_ip(value) == expected


def test_production_server_passes_only_configured_proxy_to_uvicorn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "172.30.40.2")
    monkeypatch.setattr(
        production_server.uvicorn,
        "run",
        lambda app, **kwargs: calls.append({"app": app, **kwargs}),
    )

    production_server.main()

    assert calls == [
        {
            "app": "app.main:app",
            "host": "0.0.0.0",
            "port": 8000,
            "proxy_headers": True,
            "forwarded_allow_ips": "172.30.40.2",
        }
    ]
