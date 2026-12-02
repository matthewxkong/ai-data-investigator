import asyncio
import time
from collections import deque
from collections.abc import Iterable
from typing import Protocol

from pydantic import Field

from app.errors import ApiError
from app.model_tools.contracts import Contract, ModelInput, ModelTurn, ToolCall


class Provider(Protocol):
    async def next_turn(self, request: ModelInput, *, max_output_tokens: int) -> ModelTurn: ...


class ScriptedProvider:
    def __init__(self, turns: Iterable[ModelTurn]) -> None:
        self.turns = deque(turns)

    async def next_turn(self, request: ModelInput, *, max_output_tokens: int) -> ModelTurn:
        if not self.turns:
            raise ApiError(503, "model_script_exhausted", "The simulated model has no next turn.")
        return self.turns.popleft()


class Limits(Contract):
    steps: int = Field(default=6, ge=1, le=8)
    output_tokens: int = Field(default=2048, ge=128, le=8192)
    turn_output_tokens: int = Field(default=512, ge=128, le=4096)
    timeout_seconds: float = Field(default=30.0, gt=0, le=120, allow_inf_nan=False)


class ModelSession:
    def __init__(self, provider: Provider, limits: Limits) -> None:
        self.provider = provider
        self.limits = limits
        self.deadline = time.monotonic() + limits.timeout_seconds
        self.remaining_steps = limits.steps
        self.remaining_tokens = limits.output_tokens
        self.lock = asyncio.Lock()

    async def step(self, request: ModelInput) -> ModelTurn:
        async with self.lock:
            if len(request.model_dump_json().encode("utf-8")) > 24576:
                raise ApiError(422, "model_input_limit", "The model input is too large.")
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise ApiError(408, "model_timeout", "The model time budget is exhausted.")
            if self.remaining_steps <= 0 or self.remaining_tokens < 128:
                raise ApiError(422, "model_budget", "The model step or output budget is exhausted.")
            cap = min(self.remaining_tokens, self.limits.turn_output_tokens)
            self.remaining_steps -= 1
            self.remaining_tokens -= cap
            try:
                async with asyncio.timeout(remaining):
                    turn = await self.provider.next_turn(request, max_output_tokens=cap)
            except TimeoutError:
                raise ApiError(
                    408, "model_timeout", "The model time budget is exhausted."
                ) from None
            if turn.output_tokens > cap:
                raise ApiError(503, "model_invalid_output", "The model exceeded its output limit.")
            self.remaining_tokens += cap - turn.output_tokens
            if isinstance(turn.action, ToolCall):
                try:
                    turn.action.validated_arguments()
                except ValueError:
                    raise ApiError(
                        422, "tool_arguments", "The tool arguments are invalid."
                    ) from None
            return turn
