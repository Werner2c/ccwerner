from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Protocol, runtime_checkable


@dataclass
class QuestionRequest:
    session_id: str
    question: str
    options: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@runtime_checkable
class Asker(Protocol):
    async def ask(self, request: QuestionRequest) -> str:
        ...


class UnavailableAsker:
    async def ask(self, request: QuestionRequest) -> str:
        raise RuntimeError("No interactive channel is available to ask the user")
