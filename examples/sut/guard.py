"""Process resource guard for cooperative single-file Python adapters on POSIX.

No access to API credentials or service configuration is necessary.
This is defense in depth for trusted code, not an operating system sandbox.
"""

from __future__ import annotations

import resource
import runpy
import sys


def deny_network(event: str, args: tuple) -> None:
    if event.startswith("socket."):
        raise PermissionError("network disabled")


def main() -> None:
    size = int(sys.argv[1]) * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (size, size))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    sys.addaudithook(deny_network)
    sys.argv = ["context.py"]
    runpy.run_path("context.py", run_name="__main__")


if __name__ == "__main__":
    main()
