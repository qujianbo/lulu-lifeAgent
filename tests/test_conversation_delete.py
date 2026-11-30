from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.repositories.conversations import ConversationRepository


async def test_delete_only_updates_owned_conversation_once():
    engine = create_engine("sqlite://")
    conversation = uuid4()

    class SessionAdapter:
        async def execute(self, statement):
            return session.execute(statement)

    with Session(engine) as session:
        session.execute(text("""
            CREATE TABLE conversations (
                id INTEGER PRIMARY KEY, conversation_uuid TEXT, user_id INTEGER,
                status TEXT, deleted_at TEXT, updated_at TEXT, pending_action TEXT
            )
        """))
        session.execute(
            text("INSERT INTO conversations VALUES (1, :uuid, 19, 'active', NULL, NULL, '{}')"),
            {"uuid": conversation.hex},
        )
        repo = ConversationRepository(SessionAdapter())
        assert not await repo.delete_for_user(conversation_uuid=str(conversation), user_id=20)
        assert session.execute(text("SELECT status FROM conversations")).scalar_one() == "active"
        assert await repo.delete_for_user(conversation_uuid=str(conversation), user_id=19)
        assert not await repo.delete_for_user(conversation_uuid=str(conversation), user_id=19)
        row = session.execute(
            text("SELECT status, deleted_at FROM conversations WHERE id = 1")
        ).one()
        assert row.status == "deleted" and row.deleted_at is not None
    engine.dispose()
