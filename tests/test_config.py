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


def test_render_port_and_external_url_detection(monkeypatch):
    """Verify Render PORT and RENDER_EXTERNAL_URL are auto-picked up cleanly."""
    monkeypatch.setenv("PORT", "10000")
    monkeypatch.delenv("DASHBOARD_PORT", raising=False)
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://madridista-ai.onrender.com/")
    monkeypatch.setenv("DASHBOARD_PUBLIC_URL", "http://localhost:8080")

    s = Settings.load()
    assert s.dashboard_port == 10000
    assert s.dashboard_public_url == "https://madridista-ai.onrender.com"
