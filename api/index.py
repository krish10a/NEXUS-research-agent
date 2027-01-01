"""Vercel Python serverless entrypoint exposing the NEXUS v4.0 FastAPI app."""

from nexus.api.main import app  # noqa: F401
