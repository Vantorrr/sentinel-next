"""Install a local operator key digest or revoke it. Requires direct DB access."""
import argparse
import asyncio
import re
import sys

from sqlalchemy import select

from sentinel.db.base import AsyncSessionLocal
from sentinel.db.models.tenant import User


async def configure(email: str, digest: str | None) -> None:
    if digest is not None and not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Provide the SHA-256 digest only")
    async with AsyncSessionLocal.begin() as db:
        operator = await db.scalar(select(User).where(
            User.email == email, User.id != "superadmin", User.role == "superadmin",
            User.tenant_id.is_(None), User.telegram_role.is_(None),
        ).with_for_update())
        if operator is None:
            raise ValueError("Platform account not found")
        if digest and (operator.access_key_hash or not operator.is_active):
            raise ValueError("Account is inactive or already has a key")
        operator.access_key_hash = digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--install", action="store_true", help="read a digest from standard input")
    mode.add_argument("--revoke", action="store_true")
    args = parser.parse_args()
    asyncio.run(configure(args.email, sys.stdin.readline().strip() if args.install else None))
    print("Operator key installed" if args.install else "Operator key revoked")
