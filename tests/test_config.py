"""Tests for configuration loading, validation, and defaults."""

from pathlib import Path
from app.config import Settings


def test_default_config_loading():
    """Verify settings defaults and types."""
    settings = Settings.load()
    assert settings.team.id == 86
    assert settings.team.tla == "RMA"
    assert settings.limits.football_data_max_req_per_min == 6
    assert settings.limits.max_posts_per_day == 4
    assert isinstance(settings.dry_run, bool)
    assert settings.schedule.owner_timezone == "Europe/Madrid"


def test_dry_run_override():
    """Verify DRY_RUN can be controlled via override or env."""
    settings = Settings(DRY_RUN=False)
    assert settings.dry_run is False


def test_competition_codes():
    """Verify standard primary competitions include La Liga (PD) and UCL (CL)."""
    settings = Settings.load()
    primary_codes = [c.code for c in settings.competitions.primary]
    assert "PD" in primary_codes
    assert "CL" in primary_codes
