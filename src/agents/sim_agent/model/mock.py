"""Deterministic mock VLM / LLM for offline loop smoke tests."""

from __future__ import annotations

import json
import logging

logger = logging.getLogger(__name__)

_MOCK_ENV = {
    "summary": "室内平坦地面，前方开阔，未见明显障碍",
    "objects": [],
    "terrain": "indoor_flat",
    "free_space": {
        "front": "clear",
        "left": "unknown",
        "right": "clear",
        "rear": "unknown",
    },
    "affordances": ["observe", "explore"],
    "hazards": [],
    "confidence": 0.75,
    "raw": "mock vision",
}

_MOCK_DECISION = {
    "behavior": "EXPLORE",
    "intent": "move_to_open_space",
    "target": {"direction": "front", "distance_m": 0.5},
    "interaction": None,
    "priority": "normal",
    "reason": "mock: 前方可通行，短距探索",
}


class MockVLM:
    async def describe(
        self, *, image_bytes: bytes | None, image_path: str | None, instruction: str
    ) -> str:
        _ = (image_bytes, image_path, instruction)
        return json.dumps(_MOCK_ENV, ensure_ascii=False)


class MockLLM:
    def __init__(self, preferred_functions: list[str] | None = None) -> None:
        self.preferred_functions = preferred_functions or []

    async def complete(self, prompt: str) -> str:
        _ = prompt
        # Prefer IDLE when prompt already suggests idle/stable.
        text = prompt or ""
        if "IDLE" in text and "没有需要主动移动" in text:
            decision = {
                "behavior": "IDLE",
                "intent": "observe",
                "target": None,
                "interaction": None,
                "priority": "low",
                "reason": "mock: idle",
            }
        else:
            decision = dict(_MOCK_DECISION)
            # Fix JSON null for Python None in copy — already using null via dumps of dict with None
            decision["interaction"] = None
        return json.dumps(decision, ensure_ascii=False)
