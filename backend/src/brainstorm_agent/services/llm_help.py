"""Shared output contract for help from a provider."""

from pydantic import BaseModel, ConfigDict


class HelpItem(BaseModel):
    """Help prepared for one requested question."""

    model_config = ConfigDict(extra="forbid")
    question_id: str
    # Rewritten wording for a simpler request, empty for a suggestion.
    question: str
    # Candidate answers for a suggestion, empty for a simpler request.
    options: list[str]
