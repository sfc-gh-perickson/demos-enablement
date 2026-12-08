"""Strands DecisionModel backed by Snowflake Decision, via Cortex AI Gateway's System One endpoint.

Snowflake Decision (model 'snowflake-decision') answers closed questions with typed answers, per-option
probabilities and an entropy-based confidence instead of free text. The gateway exposes it at
    POST <gateway>/v1/systemone        (Public Preview; not yet in the AI Gateway docs)
which speaks the same System One wire format Strands already implements for its hosted decision
providers. So this class is just Strands' System One request/parse logic pointed at the gateway, with
the turn headers added so each routing decision lands in the same gateway trace as the agent's turn.

Strands' ClassifierStrategy asks one "which candidate?" choice question; Decision picks the key.

Docs: https://docs.snowflake.com/en/user-guide/snowflake-cortex/snowflake-decision
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from strands.decisions._system_one_http_adapter import (  # private: re-check on Strands upgrades
    _ask_system_one,
    _raise_http_error,
    _read_payload,
    _SystemOneRequestConfig,
)
from strands.decisions.decision_model import DecisionModel
from strands.decisions.types import DecisionInput, DecisionResult, Question

from . import trace_polish
from .gateway_model import _inject_headers

MODEL_ID = "snowflake-decision"


class SnowflakeDecisionModel(DecisionModel):
    def __init__(self, *, default_min_confidence: float = 0.3, timeout: float = 30.0) -> None:
        super().__init__()
        self._url = os.environ["GATEWAY_URL"].rstrip("/") + "/v1/systemone"
        self._token = os.environ["SNOWFLAKE_PAT"]
        self._timeout = timeout
        self._config = _SystemOneRequestConfig(
            provider_name="snowflake",
            model_id=MODEL_ID,
            default_min_confidence=default_min_confidence,
            max_questions=64,
        )

    async def _transport(self, body: str) -> Any:
        # A client per call: Strands runs each sync agent call on its own event loop.
        async with httpx.AsyncClient(timeout=self._timeout, event_hooks={"request": [_inject_headers]}) as http:
            response = await http.post(
                self._url,
                content=body,
                headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
            )
        payload = _read_payload(response)
        if not response.is_success:
            _raise_http_error(self._config.provider_name, response, payload)
        if isinstance(payload, dict) and "model" not in payload:
            payload = {"model": MODEL_ID, **payload}
        trace_polish.record_decision(body, payload)
        return payload

    async def _ask(self, state: DecisionInput, questions: dict[str, Question], **kwargs: Any) -> DecisionResult:
        return await _ask_system_one(self._config, self._transport, state, questions)
