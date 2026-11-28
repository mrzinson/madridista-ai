"""External API client adapters for Madridista AI."""

from app.clients.facebook import (
    FacebookAuthError,
    FacebookClient,
    FacebookError,
    FacebookRateLimitError,
)
from app.clients.footballdata import (
    FootballDataClient,
    FootballDataPlanError,
    FootballDataRateLimitError,
)
from app.clients.gemini import GeminiClient

__all__ = [
    "FacebookAuthError",
    "FacebookClient",
    "FacebookError",
    "FacebookRateLimitError",
    "FootballDataClient",
    "FootballDataPlanError",
    "FootballDataRateLimitError",
    "GeminiClient",
]
