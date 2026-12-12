from io import BytesIO

import pytest

from atlas.compass.memory_store import MemoryStore
from atlas.compass.private_traces import PrivateTraces


class Objects:
    def __init__(self):
        self.entries = {}

    def put_object(self, **kwargs):
        assert kwargs["ServerSideEncryption"] == "AES256"
        assert kwargs["IfNoneMatch"] == "*"
        self.entries[kwargs["Bucket"], kwargs["Key"]] = kwargs["Body"]

    def get_object(self, *, Bucket, Key):
        return {"Body": BytesIO(self.entries[Bucket, Key])}


@pytest.mark.parametrize("hosted", [True, False])
def test_private_receipts_are_scoped_and_have_no_content_fields(tmp_path, hosted):
    objects = Objects()

    def store(owner):
        if hosted:
            return PrivateTraces(owner, s3=objects, bucket="test")
        return PrivateTraces(owner, local=MemoryStore(tmp_path / "test.sqlite"))

    alice, bob = store("a" * 64), store("b" * 64)
    try:
        key = alice.record(status="answer", reused=False, elapsed_ms=300)
        record = alice.get(key)
        assert record["status"] == "answer"
        assert set(record) == {"version", "source", "time", "status", "reused", "elapsed_ms", "model_calls", "usd"}
        assert bob.get(key) is None
        assert bob.get("../" + alice.prefix + key) is None
        with pytest.raises(TypeError):
            alice.record(status="unsure", reused=True, elapsed_ms=0, answer="private")
    finally:
        alice.close()
        bob.close()
