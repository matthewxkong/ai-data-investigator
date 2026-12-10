from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

ToolName = Literal["inspect_schema", "profile_data", "run_sql"]
SqlText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class NoArguments(Contract):
    pass


class QueryArguments(Contract):
    sql: SqlText


ARGUMENTS: dict[ToolName, type[Contract]] = {
    "inspect_schema": NoArguments,
    "profile_data": NoArguments,
    "run_sql": QueryArguments,
}
DESCRIPTIONS: dict[ToolName, str] = {
    "inspect_schema": "Get safe column names and inferred types for the current dataset.",
    "profile_data": "Get row counts and per-column missing and distinct counts.",
    "run_sql": "Run one policy-approved SELECT on data and receive a local result reference.",
}


class ToolCall(Contract):
    kind: Literal["tool"] = "tool"
    name: ToolName
    arguments: Annotated[str, Field(min_length=2, max_length=32768)]

    def validated_arguments(self) -> Contract:
        return ARGUMENTS[self.name].model_validate_json(self.arguments)


class ModelAnswer(Contract):
    kind: Literal["answer"] = "answer"
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8192)]


class Clarification(Contract):
    kind: Literal["clarification"] = "clarification"
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]


class Refusal(Contract):
    kind: Literal["refusal"] = "refusal"
    reason: Literal["outside_scope", "provider_declined"]


class FindingReference(Contract):
    result_id: UUID
    row: Annotated[int, Field(ge=0, le=49)] | None
    column: Annotated[int, Field(ge=0, le=11)] | None


class FindingDraft(Contract):
    kind: Literal["findings"] = "findings"
    references: tuple[FindingReference, ...] = Field(min_length=1, max_length=12)


Terminal = ModelAnswer | Clarification | Refusal
Action = ToolCall | Terminal | FindingDraft


class ModelTurn(Contract):
    action: Annotated[Action, Field(discriminator="kind")]
    output_tokens: Annotated[int, Field(ge=0)]


class ModelInput(Contract):
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
    ]
    observations: tuple[Annotated[str, Field(max_length=8192)], ...] = Field(
        default=(), max_length=8
    )
    allowed_tools: tuple[ToolName, ...] | None = Field(default=None, exclude=True)
    allow_findings: bool = Field(default=False, exclude=True)
    metric_context: Annotated[str, Field(max_length=1024)] = Field(
        default="", exclude_if=lambda value: not value
    )
    clarification: Annotated[str, Field(max_length=2700)] = Field(
        default="", exclude_if=lambda value: not value
    )
    prior_analysis: Annotated[str, Field(max_length=5120)] = Field(
        default="", exclude_if=lambda value: not value
    )


def openai_tools(
    allowed: tuple[ToolName, ...] | None = None, *, allow_findings: bool = False
) -> list[dict[str, object]]:
    specs: list[dict[str, object]] = [
        {
            "type": "function",
            "name": name,
            "description": DESCRIPTIONS[name],
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {"sql": {"type": "string"}} if name == "run_sql" else {},
                "required": ["sql"] if name == "run_sql" else [],
                "additionalProperties": False,
            },
        }
        for name in (ARGUMENTS if allowed is None else allowed)
    ]
    if allowed is not None:
        specs.extend(
            {
                "type": "function",
                "name": name,
                "description": description,
                "strict": True,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": list(properties),
                    "additionalProperties": False,
                },
            }
            for name, description, properties in (
                (
                    "ask_clarification",
                    "Ask one focused question before continuing.",
                    {"question": {"type": "string"}},
                ),
                ("decline", "End a request outside the data analysis scope.", {}),
            )
        )
    if allow_findings:
        specs.append(
            {
                "type": "function",
                "name": "report_findings",
                "description": (
                    "Select evidence cells to answer the question. Use zero-based row and column "
                    "indexes. For an empty result, set both indexes to null. Do not supply values."
                ),
                "strict": True,
                "parameters": {
                    "type": "object",
                    "required": ["references"],
                    "additionalProperties": False,
                    "properties": {
                        "references": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "result_id": {"type": "string"},
                                    "row": {"type": ["integer", "null"]},
                                    "column": {"type": ["integer", "null"]},
                                },
                                "required": ["result_id", "row", "column"],
                                "additionalProperties": False,
                            },
                        }
                    },
                },
            }
        )
    return specs
