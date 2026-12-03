"""The collection inputs: one consistent database snapshot of the frontend source."""

from __future__ import annotations

from radar_backend.adapters import database_inputs


def load_published_tracking() -> dict:
    """The tracking registry alone, for diagnostics."""
    return database_inputs.load_tracking()


def load_published_inputs() -> dict:
    return database_inputs.load_inputs()
