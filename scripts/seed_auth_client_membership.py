from __future__ import annotations

import argparse
import importlib.util
from importlib import import_module
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AUTH_API_DIR = ROOT / "services/auth-api"
AUTH_APP_DIR = AUTH_API_DIR / "app"
AUTH_PACKAGE_NAME = "nexova_auth_seed"
AUTH_PACKAGE_SPEC = importlib.util.spec_from_file_location(
    AUTH_PACKAGE_NAME,
    AUTH_APP_DIR / "__init__.py",
    submodule_search_locations=[str(AUTH_APP_DIR)],
)
if AUTH_PACKAGE_SPEC is None or AUTH_PACKAGE_SPEC.loader is None:
    raise RuntimeError("Unable to load the Auth API package")
AUTH_PACKAGE = importlib.util.module_from_spec(AUTH_PACKAGE_SPEC)
sys.modules[AUTH_PACKAGE_NAME] = AUTH_PACKAGE
AUTH_PACKAGE_SPEC.loader.exec_module(AUTH_PACKAGE)
auth_main = import_module(f"{AUTH_PACKAGE_NAME}.main")


def seed_membership(user_id: str, account_id: str, account_name: str) -> str:
    with auth_main.database() as connection:
        auth_main.initialize_auth_schema(connection)
        user = connection.execute(
            "SELECT id FROM users WHERE id = ? AND active = 1", (user_id,)
        ).fetchone()
        if user is None:
            raise RuntimeError(f"Active Auth user {user_id!r} does not exist")

        account = connection.execute(
            "SELECT id, active FROM client_accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if account is None:
            connection.execute(
                "INSERT INTO client_accounts (id, name) VALUES (?, ?)",
                (account_id, account_name),
            )
        elif not account["active"]:
            raise RuntimeError(f"Client account {account_id!r} is inactive")

        cursor = connection.execute(
            """INSERT OR IGNORE INTO user_client_accounts
               (user_id, client_account_id) VALUES (?, ?)""",
            (user_id, account_id),
        )
        return "created" if cursor.rowcount else "already_exists"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Add an existing Auth user to a test client account."
    )
    parser.add_argument("--user-id", default="local-user")
    parser.add_argument("--client-account-id", default="nexova-test-client")
    parser.add_argument("--client-account-name", default="Nexova Synthetic Test Client")
    parser.add_argument(
        "--database",
        help="Optional Auth SQLite file path; defaults to AUTH_DATABASE_PATH or the local Auth DB.",
    )
    arguments = parser.parse_args()

    if arguments.database:
        auth_main.DATABASE_PATH = Path(arguments.database).expanduser()
    result = seed_membership(
        arguments.user_id,
        arguments.client_account_id,
        arguments.client_account_name,
    )
    print(
        {
            "user_id": arguments.user_id,
            "client_account_id": arguments.client_account_id,
            "membership": result,
            "database": str(auth_main.DATABASE_PATH),
        }
    )


if __name__ == "__main__":
    main()
