"""Unit tests for strict Pydantic v2 contracts in nexus.schemas.core."""

from __future__ import annotations

from datetime import date, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from nexus.schemas.core import (
    ExtractedClaim,
    ForecastProposal,
    GatewayRequest,
    PlanSpec,
    SubtaskProposal,
    VideoKnowledgeRecord,
    VideoSegment,
)


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        ExtractedClaim(
            statement="Transformers scale efficiently with sparse attention.",
            quote_excerpt="Transformers scale efficiently with sparse attention.",
            unexpected_field="boom",  # type: ignore[call-arg]
        )


def test_truth_firewall_rejects_epistemic_and_confidence_fields() -> None:
    with pytest.raises(ValidationError):
        ExtractedClaim(
            statement="Transformers scale efficiently with sparse attention.",
            quote_excerpt="Transformers scale efficiently with sparse attention.",
            confidence=0.95,  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        ExtractedClaim(
            statement="Transformers scale efficiently with sparse attention.",
            quote_excerpt="Transformers scale efficiently with sparse attention.",
            epistemic_status="CORROBORATED",  # type: ignore[call-arg]
        )


def test_short_quote_rejected() -> None:
    with pytest.raises(ValidationError):
        ExtractedClaim(
            statement="A valid factual claim statement.",
            quote_excerpt="Too short.",
        )


def test_video_segment_rejects_inverted_timestamps() -> None:
    with pytest.raises(ValidationError):
        VideoSegment(
            start_s=12.0,
            end_s=10.0,
            modality="SPEECH",
            summary="Inverted time range.",
        )


def test_video_record_rejects_timestamp_past_duration() -> None:
    with pytest.raises(ValidationError):
        VideoKnowledgeRecord(
            source_id=uuid4(),
            coverage_mode="FULL_MULTIMODAL",
            duration_sec=60.0,
            segments=[
                VideoSegment(
                    start_s=50.0,
                    end_s=65.0,
                    modality="SPEECH",
                    summary="Exceeds total video duration.",
                )
            ],
        )


@pytest.mark.parametrize("modality", ["VISUAL_SLIDE", "VISUAL_CODE"])
def test_video_record_rejects_visual_segments_on_transcript_only(modality: str) -> None:
    with pytest.raises(ValidationError):
        VideoKnowledgeRecord(
            source_id=uuid4(),
            coverage_mode="TRANSCRIPT_ONLY",
            duration_sec=120.0,
            segments=[
                VideoSegment(
                    start_s=10.0,
                    end_s=20.0,
                    modality=modality,  # type: ignore[arg-type]
                    summary="Should not be allowed in transcript-only mode.",
                )
            ],
        )


@pytest.mark.parametrize("prob", [0.0, 0.33, 0.6, 0.99, 1.0])
def test_forecast_rejects_invalid_probabilities(prob: float) -> None:
    with pytest.raises(ValidationError):
        ForecastProposal(
            question_text="Will open-weight models match frontier accuracy by Q4?",
            p_forecast=prob,
            resolution_date=date.today() + timedelta(days=30),
        )


def test_forecast_accepts_discrete_probabilities_and_future_date() -> None:
    for prob in (0.10, 0.25, 0.50, 0.75, 0.90):
        item = ForecastProposal(
            question_text="Will open-weight models match frontier accuracy by Q4?",
            p_forecast=prob,
            resolution_date=date.today() + timedelta(days=1),
        )
        assert item.p_forecast == prob


def test_forecast_rejects_today_or_past_resolution_date() -> None:
    for offset in (0, -1, -30):
        with pytest.raises(ValidationError):
            ForecastProposal(
                question_text="Will open-weight models match frontier accuracy by Q4?",
                p_forecast=0.50,
                resolution_date=date.today() + timedelta(days=offset),
            )


def test_plan_spec_limits_and_dependencies() -> None:
    subtasks = [
        SubtaskProposal(
            task_key=f"t{i}",
            task_class="batch_extract",
            objective=f"Objective {i}",
            dag_depth=0,
        )
        for i in range(9)
    ]
    with pytest.raises(ValidationError):
        PlanSpec(run_id=uuid4(), subtasks=subtasks)

    req = GatewayRequest(
        tenant_id=uuid4(),
        task_class="adversarial_audit",
        sensitivity="PRIVATE",
        exclude_model_family="deepseek",
        prompt="Audit claim.",
    )
    assert req.exclude_model_family == "deepseek"
