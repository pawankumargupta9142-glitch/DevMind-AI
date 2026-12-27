import os
from ipaddress import IPv4Address, ip_address

import uvicorn


def trusted_proxy_ip(value: str | None = None) -> str:
    configured_value = value if value is not None else os.environ.get("FORWARDED_ALLOW_IPS")
    if configured_value is None or not configured_value.strip():
        raise ValueError("FORWARDED_ALLOW_IPS must contain the trusted proxy IPv4 address")

    try:
        address = ip_address(configured_value.strip())
    except ValueError:
        raise ValueError(
            "FORWARDED_ALLOW_IPS must be exactly one trusted proxy IPv4 address"
        ) from None

    if not isinstance(address, IPv4Address):
        raise ValueError(
            "FORWARDED_ALLOW_IPS must be exactly one trusted proxy IPv4 address"
        )
    return str(address)


def main() -> None:
    proxy_ip = trusted_proxy_ip()
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        proxy_headers=True,
        forwarded_allow_ips=proxy_ip,
    )


if __name__ == "__main__":
    main()
