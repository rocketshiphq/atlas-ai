"""In-memory Firestore with transactions, for workspace persistence tests."""
import threading
from copy import deepcopy


class FakeSnapshot:
    def __init__(self, data=None):
        self.exists = data is not None
        self._data = deepcopy(data)

    def to_dict(self):
        return deepcopy(self._data)


class FakeQuery:
    def __init__(self, client, path, filters=(), maximum=None):
        self.client = client
        self.path = tuple(path)
        self.filters = tuple(filters)
        self.maximum = maximum

    def where(self, field, operator, expected):
        if operator != "==":
            raise NotImplementedError(operator)
        return FakeQuery(
            self.client, self.path, self.filters + ((field, expected),), self.maximum
        )

    def limit(self, maximum):
        return FakeQuery(self.client, self.path, self.filters, maximum)

    def stream(self):
        values = []
        for path, data in self.client.documents.items():
            if len(path) != len(self.path) + 1 or path[:-1] != self.path:
                continue
            if all(data.get(field) == expected for field, expected in self.filters):
                values.append(FakeSnapshot(data))
        return values[: self.maximum]


class FakeDocument:
    def __init__(self, client, path):
        self.client = client
        self.path = tuple(path)

    def get(self):
        return FakeSnapshot(self.client.documents.get(self.path))

    def set(self, data):
        self.client.documents[self.path] = deepcopy(data)

    def collection(self, name):
        return FakeCollection(self.client, self.path + (name,))


class FakeCollection(FakeQuery):
    def __init__(self, client, path):
        super().__init__(client, path)

    def document(self, document_id):
        return FakeDocument(self.client, self.path + (document_id,))


class FakeTransaction:
    def __init__(self, client):
        self.client = client
        self.pending = {}

    def get(self, reference):
        if isinstance(reference, FakeQuery):
            return iter(reference.stream())
        value = self.pending.get(reference.path, self.client.documents.get(reference.path))
        return iter([FakeSnapshot(value)])

    def set(self, document, data):
        self.pending[document.path] = deepcopy(data)

    def commit(self):
        self.client.documents.update(deepcopy(self.pending))


class TransactionalFakeFirestore:
    def __init__(self):
        self.documents = {}
        self.lock = threading.Lock()

    def collection(self, name):
        return FakeCollection(self, (name,))

    def run_transaction(self, callback):
        with self.lock:
            transaction = FakeTransaction(self)
            result = callback(transaction)
            transaction.commit()
            return result
