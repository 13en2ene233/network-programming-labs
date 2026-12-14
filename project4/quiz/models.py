import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Session:
    id: str
    token: str
    user: dict
    connection: Any
    room_id: str | None = None
    offline_at: float | None = None
    max_seq: int = 0
    cache: OrderedDict = field(default_factory=OrderedDict)
    cache_bytes: int = 0


@dataclass
class Room:
    id: str
    name: str
    mode: str
    category: str
    host_id: str
    members: dict = field(default_factory=dict)
    ready: set = field(default_factory=set)
    chat: deque = field(default_factory=lambda: deque(maxlen=8))
    match: Any = None
    persisted: bool = False
    version: int = 0
    empty_since: float | None = None
