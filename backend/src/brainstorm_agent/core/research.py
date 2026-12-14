"""Typed benchmark contracts and deterministic evidence validation."""

import re
from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

# Decisions kept from a benchmark carry the feature id under this prefix.
BENCHMARK_DECISION_PREFIX = "benchmark:"


class Recommendation(StrEnum):
    """Owner-facing recommendation, never an automatic decision."""

    ADOPT = "adopt"
    ADAPT = "adapt"
    SKIP = "skip"


class SearchResult(BaseModel):
    """Normalized snippet; pages are never fetched."""

    title: str
    url: HttpUrl
    snippet: str
    provider: str


class Product(BaseModel):
    """Sourced observations of an existing product."""

    model_config = ConfigDict(extra="forbid")
    name: str
    url: HttpUrl
    summary: str
    key_features: list[str]
    pricing: str | None
    evidence_urls: list[HttpUrl]


class CandidateFeature(BaseModel):
    """An inferred recommendation requiring explicit owner selection."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(default_factory=lambda: str(uuid4()))
    feature: str
    products: list[str]
    recommendation: Recommendation
    justification: str
    evidence_urls: list[HttpUrl]


class ResearchQueries(BaseModel):
    """Bounded search plan based on stage 1 fields."""

    model_config = ConfigDict(extra="forbid")
    queries: list[str] = Field(min_length=3, max_length=5)


class ResearchSynthesis(BaseModel):
    """Untrusted model synthesis, checked against actual search evidence."""

    model_config = ConfigDict(extra="forbid")
    products: list[Product] = Field(max_length=20)
    features: list[CandidateFeature] = Field(max_length=40)
    assumptions: list[str]
    open_questions: list[str]


class Benchmark(BaseModel):
    """Immutable execution result with separately editable owner selection."""

    id: str
    version: int
    queries: list[str]
    results: list[SearchResult]
    synthesis: ResearchSynthesis
    selected_ids: list[str] = Field(default_factory=list)


class BenchmarkFeatureSnapshot(BaseModel):
    """Candidate attributes presented in a document."""

    id: str
    feature: str
    recommendation: Recommendation
    justification: str


class BenchmarkSynthesisSnapshot(BaseModel):
    """Rendered evidence, proposals and questions, including in older snapshots."""

    products: list[Product]
    features: list[BenchmarkFeatureSnapshot]
    assumptions: list[str]
    open_questions: list[str]


class BenchmarkSnapshot(BaseModel):
    """The benchmark content and owner selection shown in a document version."""

    version: int
    synthesis: BenchmarkSynthesisSnapshot
    selected_ids: list[str]

    @classmethod
    def capture(cls, benchmark: Benchmark) -> BenchmarkSnapshot:
        """Capture the benchmark data displayed by a document version.

        Args:
            benchmark (Benchmark): Research execution and the owner's selection.

        Returns:
            BenchmarkSnapshot: Rendering inputs snapshot without unused candidate evidence.
        """
        return cls(
            version=benchmark.version,
            synthesis=BenchmarkSynthesisSnapshot.model_validate(benchmark.synthesis, from_attributes=True),
            selected_ids=benchmark.selected_ids,
        )


class FeatureSelection(BaseModel):
    """Replacement selection for a specific benchmark version."""

    selected_ids: list[str] = Field(max_length=40)
    # Selection the client read before changing it: a different stored one was saved meanwhile.
    read_ids: list[str] | None = Field(default=None, max_length=40)


def validate_evidence(synthesis: ResearchSynthesis, results: list[SearchResult]) -> ResearchSynthesis:
    """Discard products and candidates without known evidence and product references.

    Args:
        synthesis (ResearchSynthesis): Untrusted synthesis.
        results (list[SearchResult]): Actual provider responses.

    Returns:
        ResearchSynthesis: Filtered synthesis with fresh server-generated candidate ids.
    """
    allowed = {str(item.url) for item in results}
    products = [
        item
        for item in synthesis.products
        if item.evidence_urls
        and str(item.url) in allowed
        and {str(url) for url in item.evidence_urls} <= allowed
    ]
    names = {item.name for item in products}
    features = [
        item.model_copy(update={"id": str(uuid4())})
        for item in synthesis.features
        if item.evidence_urls
        and item.products
        and set(item.products) <= names
        and {str(url) for url in item.evidence_urls} <= allowed
    ]
    return synthesis.model_copy(update={"products": products, "features": features})


def escape_markdown(text: str) -> str:
    """Escape untrusted snippet/model text as literal Markdown prose.

    Args:
        text (str): Untrusted text.

    Returns:
        str: Text without active Markdown or HTML syntax.
    """
    return re.sub(r"([\\`*_{}\[\]()<>!#+|~-])", r"\\\1", text)
