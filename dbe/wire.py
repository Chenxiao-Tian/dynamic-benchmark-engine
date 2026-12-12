from hashlib import sha256
from typing import Any

from totem_bench.temporal_protocol import canonical


def digest(data: Any) -> str:
    return sha256(canonical(data).encode()).hexdigest()
