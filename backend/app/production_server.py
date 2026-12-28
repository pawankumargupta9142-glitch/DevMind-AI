import os

import uvicorn


def server_port(value: str | None = None) -> int:
    configured_value = value if value is not None else os.environ.get("PORT", "8000")
    try:
        port = int(configured_value)
    except (TypeError, ValueError):
        raise ValueError("PORT must be an integer between 1 and 65535") from None

    if not 1 <= port <= 65535:
        raise ValueError("PORT must be an integer between 1 and 65535")
    return port


def main() -> None:
    port = server_port()
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=port,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
