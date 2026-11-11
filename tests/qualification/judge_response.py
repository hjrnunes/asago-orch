"""Chat completion bodies supplied by offline judge stand-ins."""

from typing import Any


def completion_body(content: str, model: Any) -> dict[str, Any]:
    return {
        "id": "test-judge-reply",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }
