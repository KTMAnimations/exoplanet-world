"""keep each observer work ordered"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from uuid import UUID
from weakref import WeakValueDictionary

from .timing import stage


#idle accounts leave no queue
_accounts: WeakValueDictionary[UUID | str, asyncio.Lock] = WeakValueDictionary()
_current: ContextVar[PortalTurn | None] = ContextVar("portal_turn", default=None)


class PortalTurn:
    """one attempt including retries"""

    def __init__(self, slot: asyncio.Semaphore, owner: UUID, observer: str):
        self.slot = slot
        #reserve in the same order
        self.locks = [_accounts.setdefault(key, asyncio.Lock()) for key in (owner, observer.upper())]
        self.held: list[asyncio.Lock] = []
        self.active = False
        self.task = None
        self.token = None

    def busy(self) -> bool:
        return self.slot.locked() or any(lock.locked() for lock in self.locks)

    @stage("queue")
    async def acquire(self) -> None:
        for lock in self.locks:
            await lock.acquire()
            self.held.append(lock)
        await self.slot.acquire()
        self.active = True
        self.task = asyncio.current_task()
        self.token = _current.set(self)

    def close(self) -> None:
        if self.token is not None:
            _current.reset(self.token)
            self.token = None
        self.task = None
        if self.active:
            self.slot.release()
            self.active = False
        while self.held:
            self.held.pop().release()
        self.locks.clear()


@asynccontextmanager
async def portal_idle():
    """yield only the portal slot"""
    turn = _current.get()
    #child tasks never release parent slot
    if turn is None or not turn.active or turn.task is not asyncio.current_task():
        yield
        return
    turn.active = False
    turn.slot.release()
    try:
        yield
    except asyncio.CancelledError:
        #unwinding caller must not queue again
        raise
    except BaseException:
        #caught error may lead to retries
        async with stage("queue"):
            await turn.slot.acquire()
        turn.active = True
        raise
    else:
        async with stage("queue"):
            await turn.slot.acquire()
        turn.active = True
