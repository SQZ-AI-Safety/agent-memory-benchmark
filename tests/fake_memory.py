"""In-memory test double; not a selectable experiment backend or persistence test."""
from copy import deepcopy

from memory_bench.memory.base import MemoryProvider


class FakeMemory(MemoryProvider):
    name = 'test-memory'
    capabilities = frozenset({'append', 'inspect', 'update', 'delete', 'snapshot'})

    def __init__(self):
        self.records = {}

    def prepare(self, store_dir, unit_ids=None, reset=True):
        self.store_dir = store_dir
        if reset:
            self.records.clear()

    def ingest(self, documents):
        self.append(documents)

    def append(self, documents):
        for doc in documents:
            self.records[doc.user_id, doc.id] = deepcopy(doc)
        return deepcopy(documents)

    def inspect(self, user_id):
        return deepcopy([doc for (uid, _), doc in self.records.items() if uid == user_id])

    def retrieve(self, query, k=10, user_id=None, query_timestamp=None):
        terms = query.lower().split()
        documents = [doc for doc in self.inspect(user_id)
                     if any(term in doc.content.lower() for term in terms)]
        return documents[:k], None

    def update(self, document):
        key = document.user_id, document.id
        if key not in self.records:
            raise KeyError(document.id)
        self.records[key] = deepcopy(document)

    def delete(self, document_id, user_id):
        del self.records[user_id, document_id]

    def snapshot(self, user_id):
        return {'user_id': user_id, 'documents': self.inspect(user_id)}

    def restore(self, state, user_id):
        if state['user_id'] != user_id:
            raise ValueError('Snapshot belongs to a different memory namespace')
        self.records = {key: doc for key, doc in self.records.items() if key[0] != user_id}
        self.append(state['documents'])
