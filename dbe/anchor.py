"""Witness and verify a tenant's audit prefix against an independently pinned receipt."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import Field, TypeAdapter

from .models import ID, Closed
from .store import Store, digest, encode, now

Hex = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Pin = tuple[Path, str]


class AnchorError(ValueError):
    """Operator-facing failures with no data from the record or environment."""


class Statement(Closed):
    protocol: Literal["dbe/audit-prefix/v1"]
    tenant_digest: Hex
    seq: int = Field(ge=1)
    head: Hex
    observed_at: str
    previous: Hex | None


class Receipt(Closed):
    statement: Statement
    signature: Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]


def _scope(tenant: str) -> str:
    if tenant == "__migrations__":
        raise AnchorError("reserved tenant")
    TypeAdapter(ID).validate_python(tenant, strict=True)
    return digest(["dbe/audit-tenant/v1", tenant])


def _write_new(path: Path, data: bytes) -> None:
    # Publish only fully written files, with no replace operation even under a race.
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "content"
        with os.fdopen(
            os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.link(staged, path)


def keygen(path: Path) -> str:
    key = Ed25519PrivateKey.generate()
    _write_new(path, key.private_bytes_raw())
    return key.public_key().public_bytes_raw().hex()


def _message(statement: Statement) -> bytes:
    return encode(statement.model_dump()).encode()


def _serialize(receipt: Receipt) -> bytes:
    return (encode(receipt.model_dump()) + "\n").encode()


def inspect(tenant: str, public_key: str, path: Path, sha256: str) -> Statement:
    """Check the pinned file and signer offline. This step says nothing about a live DB."""
    with path.open("rb") as f:
        raw = f.read(4097)
    if len(raw) > 4096 or not hmac.compare_digest(
        hashlib.sha256(raw).hexdigest(), sha256
    ):
        raise AnchorError("unexpected receipt digest or length")
    receipt = Receipt.model_validate_json(raw)
    if raw != _serialize(receipt):
        raise AnchorError("noncanonical receipt")
    statement = receipt.statement
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key))
    try:
        key.verify(bytes.fromhex(receipt.signature), _message(statement))
    except InvalidSignature as exc:
        raise AnchorError("invalid witness signature") from exc
    if statement.tenant_digest != _scope(tenant):
        raise AnchorError("wrong tenant")
    return statement


def _scan(store: Store, tenant: str, expected: Statement | None) -> tuple[int, str]:
    """One repeatable read, bounded memory even on long tenant histories."""
    _scope(tenant)
    seq, prev = 0, "0" * 64
    query = "SELECT seq,at,action,object_id,reason,prev,hash FROM audit WHERE tenant=?"
    order = " ORDER BY seq LIMIT 512"
    with store.transaction(tenant) as tx:
        events = tx.all(query + order, tenant)
        while events:
            for event in events:
                seq += 1
                head = event.pop("hash")
                if (
                    event["seq"] != seq
                    or event["prev"] != prev
                    or not hmac.compare_digest(head, tx.seal("audit", event))
                ):
                    raise AnchorError("invalid audit chain")
                if expected and seq == expected.seq and head != expected.head:
                    raise AnchorError("audit history diverged")
                prev = head
            events = tx.all(query + " AND seq>?" + order, tenant, seq)
    if expected and seq < expected.seq:
        raise AnchorError("audit rollback")
    if seq == 0:
        raise AnchorError("cannot witness empty history")
    return seq, prev


def verify(store: Store, tenant: str, public_key: str, path: Path, sha256: str) -> int:
    """Require both the witnessed prefix and a valid continuation to the current head."""
    expected = inspect(tenant, public_key, path, sha256)
    return _scan(store, tenant, expected)[0]


def create(
    store: Store,
    tenant: str,
    private: Path,
    public_key: str,
    output: Path,
    *,
    previous: Pin | None,
) -> str:
    """Issue the initial receipt or extend an externally pinned previous receipt."""
    if private.stat().st_mode & 0o077:
        raise AnchorError("witness key must be private")
    with private.open("rb") as keyfile:
        key = Ed25519PrivateKey.from_private_bytes(keyfile.read(33))
    if key.public_key().public_bytes_raw().hex() != public_key:
        raise AnchorError("unexpected witness identity")
    prior = inspect(tenant, public_key, *previous) if previous else None
    seq, head = _scan(store, tenant, prior)
    statement = Statement(
        protocol="dbe/audit-prefix/v1",
        tenant_digest=_scope(tenant),
        seq=seq,
        head=head,
        observed_at=now(),
        previous=previous[1] if previous else None,
    )
    raw = _serialize(
        Receipt(statement=statement, signature=key.sign(_message(statement)).hex())
    )
    _write_new(output, raw)
    return hashlib.sha256(raw).hexdigest()


def _db() -> Store:
    from .ops import _key

    location = os.environ["DBE_DATABASE"]
    if location.startswith(("postgresql://", "postgres://")):
        return Store(location, os.environ["DBE_SIGNING_KEY"].encode())
    if not Path(location).is_file():
        raise AnchorError("existing database required")
    return Store(location, _key(Path(location)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("keygen").add_argument("--private", type=Path, required=True)
    for name in ("create", "inspect", "verify"):
        sub = commands.add_parser(name)
        sub.add_argument("--tenant", required=True)
        sub.add_argument("--public-key", required=True)
        sub.add_argument("--file", type=Path, required=True)
        if name == "create":
            sub.add_argument("--private", type=Path, required=True)
            group = sub.add_mutually_exclusive_group(required=True)
            group.add_argument("--initial", action="store_true")
            group.add_argument("--previous", type=Path)
            sub.add_argument("--previous-sha256")
        else:
            sub.add_argument("--sha256", required=True)
    args = parser.parse_args()
    if args.action == "create" and bool(args.previous) != bool(args.previous_sha256):
        parser.error("supply both --previous and --previous-sha256")
    try:
        if args.action == "keygen":
            print(encode({"public_key": keygen(args.private)}))
            return
        if args.action == "create":
            prior = (args.previous, args.previous_sha256) if args.previous else None
            pin = create(
                _db(),
                args.tenant,
                args.private,
                args.public_key,
                args.file,
                previous=prior,
            )
            print(encode({"sha256": pin}))
            return
        statement = inspect(args.tenant, args.public_key, args.file, args.sha256)
        if args.action == "inspect":
            print(encode({"witnessed_seq": statement.seq, "database_checked": False}))
            return
        current = _scan(_db(), args.tenant, statement)[0]
        print(
            encode(
                {
                    "witnessed_seq": statement.seq,
                    "current_seq": current,
                    "database_checked": True,
                }
            )
        )
    except AnchorError as exc:
        raise SystemExit(f"audit {args.action} failed ({exc})") from None
    except Exception as exc:  # noqa: BLE001 - never print a DSN, audit record or input document
        raise SystemExit(f"audit {args.action} failed ({type(exc).__name__})") from None


if __name__ == "__main__":
    main()
