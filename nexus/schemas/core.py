"""Strict Pydantic v2 data contracts for NEXUS v4.0."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PriorityLane = Literal[
    "P0_INTERACTIVE",
    "P1_SCHEDULED_BRIEF",
    "P2_OBSERVE_ENRICH",
    "P3_ANTICIPATE_BG",
]

EpistemicStatus = Literal[
    "UNVERIFIED",
    "SUPPORTED",
    "CORROBORATED",
    "CONTESTED",
    "REFUTED",
    "SUPERSEDED",
]

CoverageMode = Literal[
    "FULL_MULTIMODAL",
    "SAMPLED_FRAMES",
    "AUDIO_PLUS_KEYFRAMES",
    "TRANSCRIPT_ONLY",
]

TaskStatus = Literal[
    "PENDING",
    "READY",
    "RUNNING",
    "WAITING",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
]

RunStatus = Literal[
    "PENDING",
    "RUNNING",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
]

Sensitivity = Literal["PUBLIC", "INTERNAL", "PRIVATE"]

VideoModality = Literal[
    "SPEECH",
    "AUDIO_EVENT",
    "VISUAL_SLIDE",
    "VISUAL_CODE",
    "VISUAL_DEMO",
    "ON_SCREEN_TEXT",
]

ALLOWED_FORECAST_PROBS: frozenset[Decimal] = frozenset(
    {
        Decimal("0.10"),
        Decimal("0.25"),
        Decimal("0.50"),
        Decimal("0.75"),
        Decimal("0.90"),
    }
)


class StrictModel(BaseModel):
    """Base contract forbidding unexpected fields."""

    model_config = ConfigDict(extra="forbid")


class SubtaskProposal(StrictModel):
    """Single deterministic DAG subtask proposed by a planner."""

    task_key: str = Field(min_length=1, max_length=128)
    task_class: str = Field(min_length=1, max_length=64)
    objective: str = Field(min_length=1, max_length=2000)
    dag_depth: int = Field(ge=0, le=3)
    depends_on: list[str] = Field(default_factory=list)
    priority_lane: PriorityLane = "P0_INTERACTIVE"


class PlanSpec(StrictModel):
    """Bounded DAG execution plan (max 8 subtasks, depth <= 3)."""

    run_id: UUID
    subtasks: list[SubtaskProposal] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def _validate_keys_and_deps(self) -> PlanSpec:
        keys = [task.task_key for task in self.subtasks]
        if len(keys) != len(set(keys)):
            raise ValueError("Duplicate task_key entries in PlanSpec.")
        key_set = set(keys)
        for task in self.subtasks:
            unknown = set(task.depends_on) - key_set
            if unknown:
                raise ValueError(
                    f"Task '{task.task_key}' depends on unknown keys: {sorted(unknown)}"
                )
            if task.task_key in task.depends_on:
                raise ValueError(f"Task '{task.task_key}' cannot depend on itself.")
        return self


class GatewayRequest(StrictModel):
    """Normalized inference request accepted by the model gateway."""

    tenant_id: UUID
    run_id: UUID | None = None
    task_id: UUID | None = None
    task_class: str = Field(min_length=1, max_length=64)
    priority_lane: PriorityLane = "P0_INTERACTIVE"
    sensitivity: Sensitivity = "PUBLIC"
    exclude_model_family: str | None = None
    prompt: str = Field(min_length=1)
    system_prompt: str | None = None
    response_schema: dict[str, Any] | None = None
    est_tokens: int = Field(default=512, ge=0)
    est_media_sec: int = Field(default=0, ge=0)
    media_url: str | None = None
    max_output_tokens: int | None = Field(default=None, ge=1, le=12000)
    is_retry: bool = False


class GatewayResponse(StrictModel):
    """Normalized inference response returned by the model gateway."""

    provider_key: str
    model_family: str
    model_slug: str
    content: str
    parsed_json: dict[str, Any] | None = None
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    media_sec: int = Field(default=0, ge=0)
    latency_ms: int = Field(ge=0)
    cache_hit: bool = False


class ExtractedClaim(StrictModel):
    """LLM-extracted claim enforcing the Truth Firewall.

    Deliberately excludes epistemic_status and any confidence percentage field.
    """

    statement: str = Field(min_length=10, max_length=2000)
    claim_type: str = Field(default="FACTUAL", min_length=1, max_length=64)
    subject_name: str | None = None
    quote_excerpt: str = Field(min_length=15, max_length=500)
    stance: Literal["SUPPORTS", "REFUTES", "CONTEXT"] = "SUPPORTS"


class ExtractionBatchOutput(StrictModel):
    """Batch of extracted claims from a single source."""

    source_id: UUID
    claims: list[ExtractedClaim] = Field(default_factory=list)


class VideoSegment(StrictModel):
    """Timestamped multimodal video segment."""

    start_s: float = Field(ge=0.0)
    end_s: float = Field(ge=0.0)
    modality: VideoModality
    summary: str = Field(min_length=1, max_length=2000)
    quote_excerpt: str | None = Field(default=None, min_length=15, max_length=500)

    @model_validator(mode="after")
    def _validate_time_order(self) -> VideoSegment:
        if self.end_s < self.start_s:
            raise ValueError("end_s must be greater than or equal to start_s.")
        return self


class VideoKnowledgeRecord(StrictModel):
    """Validated multimodal extraction result for a video source."""

    source_id: UUID
    coverage_mode: CoverageMode
    duration_sec: float | None = Field(default=None, gt=0.0)
    segments: list[VideoSegment] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_segments(self) -> VideoKnowledgeRecord:
        visual_only = {"VISUAL_SLIDE", "VISUAL_CODE"}
        for seg in self.segments:
            if self.duration_sec is not None and seg.end_s > self.duration_sec:
                raise ValueError(
                    f"Segment end_s ({seg.end_s}) exceeds duration_sec ({self.duration_sec})."
                )
            if self.coverage_mode == "TRANSCRIPT_ONLY" and seg.modality in visual_only:
                raise ValueError(
                    f"Modality '{seg.modality}' is invalid when coverage_mode is TRANSCRIPT_ONLY."
                )
        return self


class ForecastProposal(StrictModel):
    """Discrete calibrated forecast proposal."""

    question_text: str = Field(min_length=10, max_length=1000)
    p_forecast: float
    resolution_date: date
    rationale: str | None = None

    @field_validator("p_forecast")
    @classmethod
    def _validate_discrete_prob(cls, value: float) -> float:
        dec = Decimal(str(value)).quantize(Decimal("0.01"))
        if dec not in ALLOWED_FORECAST_PROBS:
            raise ValueError(
                f"p_forecast must be one of {sorted(float(p) for p in ALLOWED_FORECAST_PROBS)}."
            )
        return float(dec)

    @field_validator("resolution_date")
    @classmethod
    def _validate_future_date(cls, value: date) -> date:
        if value <= date.today():
            raise ValueError("resolution_date must be strictly in the future.")
        return value
