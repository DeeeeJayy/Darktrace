"""Create an application user profile from a trusted local shell."""
from __future__ import annotations

import asyncio
from getpass import getpass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

import db_utils as db
from app.core.security import hash_password

ROLES = ("analyst", "investigator", "supervisor", "auditor", "readonly")


async def create_profile() -> None:
    username = input("New username: ").strip().lower()
    email = input("Email: ").strip()
    print("Roles: " + ", ".join(ROLES))
    role = input("Role [analyst]: ").strip().lower() or "analyst"
    if role not in ROLES:
        raise ValueError("Choose one of the listed roles.")
    if not username or not email:
        raise ValueError("Username and email are required.")

    password = ""
    for _ in range(3):
        candidate = getpass("Password (minimum 12 characters): ")
        confirm = getpass("Confirm password: ")
        if len(candidate) < 12:
            print("Password must contain at least 12 characters.")
        elif candidate != confirm:
            print("Passwords do not match.")
        else:
            password = candidate
            break
    if not password:
        raise ValueError("Profile creation cancelled; no account was created.")

    await db.init_pool()
    try:
        await db.init_schema()
        user = await db.create_user(username, email, hash_password(password), role=role)
        await db.append_audit_event(
            usr_id=None,
            action="user.provision.local_cli",
            entity_type="user",
            entity_id=user["usr_id"],
            details={"role": role, "username": username},
        )
        print(f"Created {role} profile '{username}'.")
    finally:
        await db.close_pool()


if __name__ == "__main__":
    try:
        asyncio.run(create_profile())
    except (ValueError, RuntimeError, db.DatabaseError) as exc:
        import sys

        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
