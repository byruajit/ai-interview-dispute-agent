"""The structured-output call falls back to the provider's default method if JSON schema is refused."""
from agent.llm import Assessment, ChatModel


class _Runner:
    def __init__(self, method, calls):
        self.method, self.calls = method, calls

    def invoke(self, prompt):
        self.calls.append(self.method)
        if self.method == "json_schema":
            raise RuntimeError("json_schema not supported")
        return {"raw": None, "parsed": Assessment(txn_id="T-9002", confidence=7)}


class _Chat:
    def __init__(self):
        self.calls = []

    def with_structured_output(self, schema, include_raw=False, method=None):
        return _Runner(method, self.calls)


def test_falls_back_and_remembers():
    model = ChatModel.__new__(ChatModel)
    model._chat, model._methods = _Chat(), ["json_schema", None]
    a, _ = model.assess([{"role": "user", "content": "hi"}], {}, [])
    assert a.txn_id == "T-9002" and a.confidence == 1.0
    model.assess([{"role": "user", "content": "hi"}], {}, [])
    assert model._chat.calls == ["json_schema", None, None]
