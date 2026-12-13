import importlib
import importlib.util
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
AUTH_APP_DIR = ROOT / "services" / "auth-api" / "app"
PACKAGE_NAME = "nexova_auth_api_test_package"

if PACKAGE_NAME not in sys.modules:
    package_spec = importlib.util.spec_from_file_location(
        PACKAGE_NAME,
        AUTH_APP_DIR / "__init__.py",
        submodule_search_locations=[str(AUTH_APP_DIR)],
    )
    package = importlib.util.module_from_spec(package_spec)
    sys.modules[PACKAGE_NAME] = package
    package_spec.loader.exec_module(package)

auth_main = importlib.import_module(f"{PACKAGE_NAME}.main")
auth_passwords = importlib.import_module(f"{PACKAGE_NAME}.passwords")


def test_login_returns_only_active_user_client_memberships(monkeypatch, tmp_path):
    database_path = tmp_path / "auth.db"
    monkeypatch.setattr(auth_main, "DATABASE_PATH", database_path)

    with TestClient(auth_main.app) as client:
        with auth_main.database() as connection:
            connection.execute(
                "INSERT INTO users (id, username, password_hash) VALUES (?, ?, ?)",
                ("user-1", "test-user", auth_passwords.hash_password("test-password")),
            )
            connection.executemany(
                "INSERT INTO client_accounts (id, name, active) VALUES (?, ?, ?)",
                [
                    ("account-a", "Test Account A", 1),
                    ("account-b", "Test Account B", 1),
                    ("account-disabled", "Disabled Account", 0),
                ],
            )
            connection.executemany(
                "INSERT INTO user_client_accounts (user_id, client_account_id) VALUES (?, ?)",
                [
                    ("user-1", "account-a"),
                    ("user-1", "account-b"),
                    ("user-1", "account-disabled"),
                ],
            )

        login = client.post(
            "/login", json={"username": "test-user", "password": "test-password"}
        )
        assert login.status_code == 200
        assert login.json()["clientAccounts"] == ["account-a", "account-b"]

        validated_session = client.post(
            "/login",
            headers={"Authorization": f"Bearer {login.json()['token']}"},
        )

    assert validated_session.status_code == 200
    assert validated_session.json()["userId"] == "user-1"
    assert validated_session.json()["clientAccounts"] == ["account-a", "account-b"]
