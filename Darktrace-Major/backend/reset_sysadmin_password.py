"""Reset a sysadmin password from a trusted local shell.

Run from the backend directory after the local PostgreSQL service is running:
    python reset_sysadmin_password.py
"""
from __future__ import annotations

import asyncio
from getpass import getpass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

import db_utils as db
from app.core.security import hash_password


async def reset_password() -> None:
    await db.init_pool()
    try:
        username = input("Sysadmin username [admin]: ").strip() or "admin"
        user = await db.get_user_by_username(username, include_hash=False)
        if not user or user.get("role") != "sysadmin":
            raise RuntimeError(f"No sysadmin account found for username '{username}'.")
        password = ""
        for _ in range(3):
            candidate = getpass("New password (minimum 12 characters): ")
            confirm = getpass("Confirm new password: ")
            if len(candidate) < 12:
                print("Password must contain at least 12 characters.")
            elif candidate != confirm:
                print("Passwords do not match.")
            else:
                password = candidate
                break
        if not password:
            raise RuntimeError("Password reset cancelled after invalid entries; no changes made.")
        await db.set_password_hash(user["usr_id"], hash_password(password))
        print(f"Password reset successfully for sysadmin '{username}'.")
    finally:
        await db.close_pool()


if __name__ == "__main__":
    try:
        asyncio.run(reset_password())
    except (ValueError, RuntimeError) as exc:
        import sys

        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
