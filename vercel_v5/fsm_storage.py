"""PostgreSQL-backed aiogram FSM storage for Vercel's stateless workers."""
import json
from sqlalchemy.dialects.postgresql import insert
from aiogram.fsm.storage.base import BaseStorage, StorageKey, StateType
from database import async_session, FSMRecord


class DatabaseFSMStorage(BaseStorage):
    @staticmethod
    def _key(key: StorageKey) -> str:
        parts = (key.bot_id, key.chat_id, key.user_id, getattr(key, "thread_id", None),
                 getattr(key, "business_connection_id", None), getattr(key, "destiny", "default"))
        return ":".join("" if part is None else str(part) for part in parts)

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        value = state.state if hasattr(state, "state") else state
        statement = insert(FSMRecord).values(key=self._key(key), state=value, data="{}")
        statement = statement.on_conflict_do_update(index_elements=[FSMRecord.key], set_={"state": value})
        async with async_session() as session:
            await session.execute(statement)
            await session.commit()

    async def get_state(self, key: StorageKey) -> str | None:
        from config import ADMIN_ID
        if key.user_id != ADMIN_ID or key.chat_id != ADMIN_ID:
            return None
        async with async_session() as session:
            record = await session.get(FSMRecord, self._key(key))
            return record.state if record else None

    async def set_data(self, key: StorageKey, data: dict) -> None:
        encoded = json.dumps(data or {}, ensure_ascii=False, default=str)
        statement = insert(FSMRecord).values(key=self._key(key), state=None, data=encoded)
        statement = statement.on_conflict_do_update(index_elements=[FSMRecord.key], set_={"data": encoded})
        async with async_session() as session:
            await session.execute(statement)
            await session.commit()

    async def get_data(self, key: StorageKey) -> dict:
        async with async_session() as session:
            record = await session.get(FSMRecord, self._key(key))
            if not record or not record.data:
                return {}
            try:
                result = json.loads(record.data)
                return result if isinstance(result, dict) else {}
            except (TypeError, json.JSONDecodeError):
                return {}

    async def update_data(self, key: StorageKey, data: dict) -> dict:
        current = await self.get_data(key)
        current.update(data or {})
        await self.set_data(key, current)
        return current.copy()

    async def close(self) -> None:
        return None
