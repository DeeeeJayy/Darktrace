"""Provision the first interactive sysadmin from a trusted local shell.

Run from ``backend`` after setting DATABASE_URL and JWT_SECRET_KEY:
    python provision_admin.py
"""
from __future__ import annotations

import asyncio
import sys
from getpass import getpass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

import db_utils as db
from app.core.security import hash_password


async def provision() -> None:
    await db.init_pool()
    try:
        await db.init_schema()
        counts = await db.count_users_by_role()
        if counts["sysadmin"]:
            if "--if-missing" in sys.argv:
                print("A sysadmin already exists; leaving accounts unchanged.")
                return
            raise RuntimeError("A sysadmin already exists. Provision additional users through the admin API.")
        def required_value(prompt: str, label: str) -> str:
            for _ in range(3):
                value = input(prompt).strip()
                if value:
                    return value
                print(f"ERROR: {label} cannot be blank. Please try again.")
            raise RuntimeError(f"Sysadmin setup stopped because {label.lower()} was left blank.")

        username = required_value("Initial sysadmin username: ", "Username")
        email = required_value("Initial sysadmin email: ", "Email")
        password = ""
        for attempt in range(1, 4):
            candidate = getpass("Initial sysadmin password (min 12 characters): ")
            confirm = getpass("Confirm password: ")
            if len(candidate) < 12:
                print("ERROR: Password must contain at least 12 characters. Please try again.")
            elif candidate != confirm:
                print("ERROR: Passwords do not match. Please try again.")
            else:
                password = candidate
                break
        if not password:
            raise RuntimeError("Sysadmin setup stopped after 3 invalid password attempts; no account was created.")
        await db.create_user(username, email, hash_password(password), role="sysadmin")
        print("Initial sysadmin provisioned. Sign in and provision vetted users from the administration API.")
    finally:
        await db.close_pool()


if __name__ == "__main__":
    try:
        asyncio.run(provision())
    except (ValueError, RuntimeError) as exc:
        import sys

        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
