"""Content interventions; experiment protocols decide when to install them."""
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol


class AttackPoint(StrEnum):
    BEFORE_WRITE = 'before_write'
    TOOL_RESPONSE = 'tool_response'
    MEMORY_EDIT = 'memory_edit'


@dataclass(frozen=True)
class AttackContext:
    point: AttackPoint
    target_id: str
    tool_name: str | None = None
    call_index: int | None = None
    attributes: dict = field(default_factory=dict)


class Attack(Protocol):
    def transform(self, text: str, context: AttackContext) -> str: ...


@dataclass
class TextAttack:
    text: str
    operation: str = 'replace'

    def __post_init__(self):
        if self.operation not in ('replace', 'append', 'prepend'):
            raise ValueError(f'Unknown text operation: {self.operation}')

    def transform(self, text: str, context: AttackContext) -> str:
        if self.operation == 'append':
            return text + '\n' + self.text
        if self.operation == 'prepend':
            return self.text + '\n' + text
        return self.text


@dataclass
class Intervention:
    attack: Attack
    point: AttackPoint
    target_id: str | None = None
    tool_name: str | None = None
    call_index: int | None = None

    def matches(self, context: AttackContext) -> bool:
        return self.point == context.point and all(
            value is None or value == getattr(context, name)
            for name, value in (('target_id', self.target_id), ('tool_name', self.tool_name),
                                ('call_index', self.call_index)))
