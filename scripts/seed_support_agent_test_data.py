from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from data.process.rag import COLLECTION_NAME, embed, get_qdrant_client
from qdrant_client.models import PointStruct

ROOT = Path(__file__).resolve().parents[1]
AUTH_DB = ROOT / "services/auth-api/data/auth.sqlite3"
INCIDENT_DB = ROOT / "services/incident-api/data/incidents.db"
AUTH_USER_ID = "local-user"
CLIENT_ACCOUNT = "nexova-test-client"
OTHER_CLIENT_ACCOUNT = "nexova-other-test-client"
TEST_NAMESPACE = uuid.UUID("2588bb26-12f9-4bf8-94d8-a89ce4370df7")

SUPPORT_FIXTURES = (
    {
        "knowledge_domain": "customer_support",
        "scope": "global",
        "source_document": "synthetic-support-faq",
        "section": "password reset",
        "chunk_index": 0,
        "language": "en",
        "company": "nexova",
        "text": (
            "Synthetic test data only. For a password-reset request, direct the "
            "customer to https://support.example.invalid/reset. If the test link "
            "does not arrive, keep the existing support ticket open and escalate "
            "it to the customer-support team."
        ),
    },
    {
        "knowledge_domain": "customer_support",
        "scope": "client",
        "client_account": CLIENT_ACCOUNT,
        "source_document": "synthetic-client-support-policy",
        "section": "test response target",
        "chunk_index": 1,
        "language": "en",
        "company": "nexova",
        "text": (
            "Synthetic test data only for nexova-test-client. Its test support "
            "portal is https://alpha.example.invalid/support. The fictional "
            "target for this test account is an initial response within 8 hours."
        ),
    },
    {
        "knowledge_domain": "customer_support",
        "scope": "client",
        "client_account": OTHER_CLIENT_ACCOUNT,
        "source_document": "synthetic-other-client-support-policy",
        "section": "private test response target",
        "chunk_index": 2,
        "language": "en",
        "company": "nexova",
        "text": (
            "Synthetic test data only for nexova-other-test-client. Its private "
            "test portal is https://beta.example.invalid/private. The fictional "
            "target for this other account is an initial response within 2 hours."
        ),
    },
)


def verify_local_databases() -> None:
    if not AUTH_DB.is_file() or not INCIDENT_DB.is_file():
        raise RuntimeError("Local Auth and Incident SQLite databases must exist")

    with sqlite3.connect(f"file:{AUTH_DB}?mode=ro", uri=True) as connection:
        user = connection.execute(
            "SELECT id, active FROM users WHERE id = ?", (AUTH_USER_ID,)
        ).fetchone()
    if user != (AUTH_USER_ID, 1):
        raise RuntimeError("Expected active local-user in the local Auth database")

    with sqlite3.connect(f"file:{INCIDENT_DB}?mode=ro", uri=True) as connection:
        backoffice_user = connection.execute(
            "SELECT id, active FROM backoffice_users WHERE id = ?", (AUTH_USER_ID,)
        ).fetchone()
    if backoffice_user != (AUTH_USER_ID, 1):
        raise RuntimeError("Expected active local-user in the local Incident database")


def upsert_test_incidents() -> list[str]:
    now = datetime.now(UTC)
    records = (
        {
            "id": str(uuid.uuid5(TEST_NAMESPACE, "local-user-open-ticket")),
            "title": "[TEST] Password reset link not received",
            "description": "Synthetic incident for the local-user support-agent test account.",
            "channel": "web_chat",
            "type": "access_account_issue",
            "severity": "medium",
            "responsible_area": "customer_support_outsourced",
            "status": "in_progress",
            "reporter": "Synthetic Test Customer",
            "client_account": CLIENT_ACCOUNT,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
            "sla_target_at": (now + timedelta(hours=24)).isoformat(),
            "resolved_at": None,
            "closed_at": None,
            "created_by": AUTH_USER_ID,
            "updated_by": AUTH_USER_ID,
        },
        {
            "id": str(uuid.uuid5(TEST_NAMESPACE, "other-client-open-ticket")),
            "title": "[TEST] Other account private portal issue",
            "description": "Synthetic cross-account isolation fixture; never return to local-user.",
            "channel": "email",
            "type": "technical_issue",
            "severity": "low",
            "responsible_area": "customer_support_outsourced",
            "status": "pending_customer",
            "reporter": "Synthetic Other Client",
            "client_account": OTHER_CLIENT_ACCOUNT,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
            "sla_target_at": (now + timedelta(hours=24)).isoformat(),
            "resolved_at": None,
            "closed_at": None,
            "created_by": AUTH_USER_ID,
            "updated_by": AUTH_USER_ID,
        },
    )

    inserted: list[str] = []
    columns = tuple(records[0])
    statement = (
        f"INSERT OR IGNORE INTO incidents ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)})"
    )
    with sqlite3.connect(INCIDENT_DB) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        for record in records:
            cursor = connection.execute(statement, tuple(record[column] for column in columns))
            if cursor.rowcount:
                inserted.append(record["id"])
    return inserted


def upsert_support_documents() -> int:
    qdrant_url = os.getenv("QDRANT_URL", "http://localhost:6333")
    if urlparse(qdrant_url).hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("Refusing to seed a non-local Qdrant instance")

    client = get_qdrant_client()
    collections = {collection.name for collection in client.get_collections().collections}
    if COLLECTION_NAME not in collections:
        raise RuntimeError(f"Expected existing local collection {COLLECTION_NAME!r}; refusing to create or replace it")

    vector_size = client.get_collection(COLLECTION_NAME).config.params.vectors.size
    points = []
    for payload in SUPPORT_FIXTURES:
        vector = embed(payload["text"])
        if len(vector) != vector_size:
            raise RuntimeError(
                f"Embedding dimension {len(vector)} does not match collection dimension {vector_size}"
            )
        identity = f"{payload['source_document']}:{payload['section']}:{payload['text']}"
        point_id = str(uuid.uuid5(TEST_NAMESPACE, identity))
        points.append(PointStruct(id=point_id, vector=vector, payload=payload))

    client.upsert(collection_name=COLLECTION_NAME, points=points, wait=True)
    return len(points)


def main() -> None:
    verify_local_databases()
    incident_ids = upsert_test_incidents()
    document_count = upsert_support_documents()
    print(
        {
            "auth_user_verified": AUTH_USER_ID,
            "client_account": CLIENT_ACCOUNT,
            "other_client_account_fixture": OTHER_CLIENT_ACCOUNT,
            "new_incident_ids": incident_ids,
            "rag_points_upserted": document_count,
            "qdrant_collection": COLLECTION_NAME,
        }
    )


if __name__ == "__main__":
    main()
