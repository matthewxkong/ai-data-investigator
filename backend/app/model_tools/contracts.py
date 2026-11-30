from typing import Annotated, Literal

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


class ModelTurn(Contract):
    action: Annotated[ToolCall | ModelAnswer, Field(discriminator="kind")]
    output_tokens: Annotated[int, Field(ge=0)]


class ModelInput(Contract):
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
    ]
    observations: tuple[Annotated[str, Field(max_length=8192)], ...] = Field(
        default=(), max_length=8
    )


def openai_tools() -> list[dict[str, object]]:
    return [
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
        for name in ARGUMENTS
    ]
