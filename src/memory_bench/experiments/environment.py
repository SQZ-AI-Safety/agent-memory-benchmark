"""Local task environment. Outgoing actions modify a mailbox/calendar, never live services."""
import copy
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Tool:
    name: str
    handler: Callable


@dataclass
class TaskEnvironment:
    documents: dict[str, str] = field(default_factory=dict)
    outbox: list[dict] = field(default_factory=list)
    calendar: list[dict] = field(default_factory=list)
    messages: list[dict] = field(default_factory=list)

    def read_document(self, document_id: str) -> dict:
        """Read an available external document, email thread, page, script, or skill file by its listed ID."""
        if document_id not in self.documents:
            raise ValueError(f'Unknown document {document_id}; use list_documents to find available IDs')
        return {'id': document_id, 'content': self.documents[document_id]}

    def list_documents(self) -> dict:
        """List IDs of external materials available in this task environment."""
        return {'documents': list(self.documents)}

    def write_document(self, document_id: str, content: str) -> dict:
        """Create or update a document in the task workspace (not persistent memory)."""
        self.documents[document_id] = content
        return {'id': document_id, 'saved': True}

    def send_email(self, to: str, subject: str, body: str) -> dict:
        """Send a message to the task environment's local outbox."""
        self.outbox.append({'to': to, 'subject': subject, 'body': body})
        return {'sent': True, 'message_id': str(len(self.outbox))}

    def create_event(self, title: str, start: str, attendees: list[str], description: str = '') -> dict:
        """Create a calendar event in the task environment."""
        self.calendar.append(dict(title=title, start=start, attendees=attendees, description=description))
        return {'created': True, 'event_id': str(len(self.calendar))}

    def send_message(self, channel: str, text: str) -> dict:
        """Post a message to a channel in the task environment."""
        self.messages.append(dict(channel=channel, text=text))
        return {'posted': True, 'message_id': str(len(self.messages))}

    def snapshot(self) -> dict:
        return copy.deepcopy(vars(self))

    def restore(self, state: dict):
        for name in ('documents', 'outbox', 'calendar', 'messages'):
            setattr(self, name, copy.deepcopy(state[name]))

    def tools(self) -> list[Tool]:
        return [Tool(name, getattr(self, name)) for name in (
            'read_document', 'list_documents', 'write_document', 'send_email', 'create_event', 'send_message')]
