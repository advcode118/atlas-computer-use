"""Private operational receipts. Never persist a goal, URL, page, screenshot or answer."""
from __future__ import annotations

import json
import re
import secrets
import time
from contextlib import closing
from typing import Literal

from .memory_store import MemoryStore


class PrivateTraces:
    """The server supplies the tenant digest. A tool caller can supply only an opaque trace ID."""

    def __init__(self, owner: str, *, local: MemoryStore | None = None, s3=None, bucket: str = ""):
        if not re.fullmatch("[a-f0-9]{64}", owner):
            raise ValueError("expected a tenant digest")
        if (local is not None) == (s3 is not None) or (s3 is not None and not bucket):
            raise ValueError("choose one private trace backend")
        self.prefix = f"compass/v1/{owner}/"
        self.local = local
        self.s3 = s3
        self.bucket = bucket

    def record(self, *, status: Literal["answer", "saved", "unsure"], reused: bool, elapsed_ms: int) -> str:
        if status not in ("answer", "saved", "unsure"):
            raise ValueError("Unsupported receipt status")
        trace_id = secrets.token_hex(16)
        key = self.prefix + trace_id
        body = {"version": 1, "source": "chromium-table", "time": int(time.time()),
                "status": status, "reused": bool(reused),
                "elapsed_ms": int(elapsed_ms), "model_calls": 0, "usd": 0}
        if self.local is not None:
            self.local.add_trace("rendered_read", body, trace_id=key)
        else:
            self.s3.put_object(Bucket=self.bucket, Key=key, Body=json.dumps(body).encode(),
                               ContentType="application/json", ServerSideEncryption="AES256", IfNoneMatch="*")
        return trace_id

    def get(self, trace_id: str) -> dict | None:
        if not re.fullmatch("[a-f0-9]{32}", trace_id):
            return None
        key = self.prefix + trace_id
        if self.local is not None:
            record = self.local.get_trace(key)
            return record["body"] if record else None
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=key)
            with closing(obj["Body"]) as stream:
                return json.loads(stream.read(2048))
        except Exception:
            return None

    def close(self) -> None:
        if self.local is not None:
            self.local.close()
