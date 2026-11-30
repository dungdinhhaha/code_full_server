"""Local trace-correlated operational evidence for SMIOT."""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from functools import wraps
from typing import Any, Callable, Iterator

from dotenv import load_dotenv
from service.logger import get_logger

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(PROJECT_ROOT, ".env"))

logger = get_logger("OBSERVABILITY")
_initialized = False
_tracer = None
_llmobs = None


def initialize_tracing() -> bool:
    """Enable process-local tracing. This function never imports external SDKs."""
    return True


@contextmanager
def llm_observation(model_name: str, operation: str = "generateContent"):
    # Existing model call sites may keep redacted usage handling optional.
    yield None


class LocalSpan:
    def __init__(self, operation, resource, tags, parent=None):
        import uuid
        self.trace_id = getattr(parent, "trace_id", None) or uuid.uuid4().hex
        self.span_id = uuid.uuid4().hex[:16]
        self.operation, self.resource, self.tags = operation, resource, dict(tags)
        self.error = False

    def set_tag(self, key, value):
        self.tags[key] = value

    def set_exc_info(self, *args):
        self.error = True


from contextvars import ContextVar
_current_span = ContextVar("smiot_local_span", default=None)


@contextmanager
def trace_span(operation: str, resource: str | None = None, child_of: Any = None, **tags: Any) -> Iterator[Any]:
    from service.local_observability import record_local
    span = LocalSpan(operation, resource or operation, tags, child_of or _current_span.get())
    token = _current_span.set(span)
    started = time.perf_counter()
    try:
        yield span
    except Exception:
        span.error = True
        raise
    finally:
        _current_span.reset(token)
        record_local("local_trace_spans", {"operation": operation, "resource": span.resource,
            "trace_id": span.trace_id, "span_id": span.span_id,
            "incident_id": span.tags.get("incident.id"), "tags": span.tags,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2), "error": span.error,
            "source": "smiot_local"})


def traced(operation: str, resource: str | None = None) -> Callable:
    """Decorator for existing synchronous application boundaries."""
    def decorate(func: Callable) -> Callable:
        @wraps(func)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            with trace_span(operation, resource or func.__name__):
                return func(*args, **kwargs)
        return wrapped
    return decorate


def inject_mqtt_trace_context(payload: dict[str, Any]) -> dict[str, Any]:
    span = _current_span.get()
    if span:
        payload["_smiot_trace_context"] = {"trace_id": span.trace_id, "span_id": span.span_id}
    return payload


def traced_mqtt_callback(operation: str) -> Callable:
    """Trace an MQTT callback as a child of the publisher when context is present."""
    def decorate(func: Callable) -> Callable:
        @wraps(func)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            parent = None
            topic = None
            farm_key = "greenhouse_a"
            incident_id = None
            message_id = None
            try:
                msg = args[2]
                topic = msg.topic
                payload = json.loads(msg.payload.decode("utf-8"))
                farm_key = payload.get("farm_key", farm_key)
                incident_id = payload.get("incident_id")
                message_id = payload.get("message_id") or payload.get("sample_sequence")
                carrier = payload.get("_smiot_trace_context") or {}
                if carrier.get("trace_id"):
                    parent = type("Parent", (), {"trace_id": str(carrier["trace_id"])})()
            except Exception:
                pass

            with trace_span(operation, resource=topic or operation, child_of=parent,
                            **{"mqtt.topic": topic, "farm.key": farm_key,
                               "incident.id": incident_id, "smiot.message_id": message_id}):
                if incident_id:
                    try:
                        from service.incident_lifecycle import add_incident_trace_evidence
                        span = _current_span.get()
                        add_incident_trace_evidence(str(incident_id), trace_id=str(span.trace_id) if span else None,
                                                    message_id=str(message_id) if message_id else None)
                    except Exception:
                        logger.exception("Could not attach MQTT trace evidence to incident")
                return func(*args, **kwargs)
        return wrapped
    return decorate
