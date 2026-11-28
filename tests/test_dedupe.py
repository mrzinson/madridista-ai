"""Tests for rapidfuzz deduplication and opener variety checks."""

from app.services.dedupe import check_similarity


def test_dedupe_rejects_near_duplicate():
    recent = [
        "Full time. 2-0 against Sevilla. Heart rate: illegal. Trust the process. 🤍 #HalaMadrid"
    ]
    candidate = "Full time. 2-0 against Sevilla. Heart rate: illegal! Trust the process. 🤍 #HalaMadrid"
    res = check_similarity(candidate, recent, threshold=0.8)
    assert res.is_duplicate is True
    assert res.max_similarity >= 0.8


def test_dedupe_rejects_repeated_opener():
    recent = ["Another weekend, another opponent thinking they can stop Real Madrid."]
    candidate = "Another weekend, another opponent hoping for a miracle at the Bernabeu."
    res = check_similarity(candidate, recent, threshold=0.8)
    assert res.is_duplicate is True
    assert "Repeated opener" in res.reason


def test_dedupe_allows_fresh_post():
    recent = ["Pre-match mood: calm. Checking the clock every 4 seconds."]
    candidate = "Three points secured against Sevilla and the Bernabeu is dancing tonight! 🤍"
    res = check_similarity(candidate, recent, threshold=0.8)
    assert res.is_duplicate is False
