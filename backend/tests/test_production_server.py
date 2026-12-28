import pytest

from app import production_server


def test_production_server_does_not_trust_forwarded_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    monkeypatch.setenv("PORT", "10000")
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
            "port": 10000,
            "proxy_headers": False,
        }
    ]


def test_production_server_defaults_to_port_8000(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setattr(
        production_server.uvicorn,
        "run",
        lambda app, **kwargs: calls.append({"app": app, **kwargs}),
    )

    production_server.main()

    assert calls[0]["port"] == 8000


@pytest.mark.parametrize("value", ["", "abc", "0", "65536", "-1"])
def test_server_port_rejects_invalid_values(value: str) -> None:
    with pytest.raises(ValueError, match="PORT must be an integer between 1 and 65535"):
        production_server.server_port(value)
