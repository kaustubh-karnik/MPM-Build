"""Restricted internet access for sandboxes ("package sites only").

The sandbox has no network interface besides localhost. A relay container in its network namespace (relay.py)
listens there and passes connections over a Unix socket to the proxy service (proxy.py), which connects only to
the hosts in policy.py and the ones an admin added to the project. Programs find it through HTTPS_PROXY.

Standard library only: the relay runs once per sandbox and should stay small.
"""

PORT = 47128  # on the sandbox's localhost
SOCKET = "/egress/proxy.sock"
# Part of a sandbox's environment key. Raise it when the relay or its protocol changes, so running ones are replaced.
VERSION = 1


def proxy_env(service_names: list[str]) -> dict[str, str]:
    """What makes package managers use the proxy. Tests talking to localhost or a service must not."""
    url = f"http://127.0.0.1:{PORT}"
    direct = ",".join(["localhost", "127.0.0.1", "::1", "0.0.0.0", ".localhost", *service_names])
    java = f"-Dhttps.proxyHost=127.0.0.1 -Dhttps.proxyPort={PORT}"
    return {
        "HTTPS_PROXY": url, "https_proxy": url, "HTTP_PROXY": url, "http_proxy": url, "NO_PROXY": direct, "no_proxy": direct,
        # Java reads none of the above.
        "GRADLE_OPTS": java, "MAVEN_OPTS": f"{java} -Daether.connector.http.useSystemProperties=true",
    }  # fmt: skip
