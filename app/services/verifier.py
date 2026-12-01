"""Two-stage draft verification: deterministic rule checks + Gemini temp=0 verifier."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from langdetect import DetectorFactory, LangDetectException, detect_langs

from app.clients.gemini import GeminiClient
from app.logging_conf import get_logger

# Make langdetect deterministic
DetectorFactory.seed = 0

logger = get_logger("madridista.services.verifier")

MAX_EMOJIS = 3
MAX_HASHTAGS = 2
MIN_LENGTH = 10
MAX_LENGTH = 1500

BANNED_PHRASES = (
    "like to win",
    "share to win",
    "like and share",
    "tag a friend",
    "tag 5 friends",
    "tag your friends",
    "comment to win",
    "bet now",
    "free bet",
    "promo code",
    "betting odds",
    "sportsbook",
    "casino",
)

# Numbers commonly used in casual football banter without asserting match stats
ALLOWED_NUMBERS = {
    "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14",
    "15", "16", "17", "18", "19", "20", "21", "22", "23", "25", "30", "35",
    "40", "45", "48", "50", "60", "70", "75", "80", "85", "90", "91", "93",
    "95", "100", "120", "2000", "2001", "2002", "2003", "2004", "2005", "2006",
    "2007", "2008", "2009", "2010", "2011", "2012", "2013", "2014", "2015", "2016",
    "2017", "2018", "2019", "2020", "2021", "2022", "2023", "2024", "2025", "2026",
}

# Common capitalized words in English / Real Madrid fan banter that are not player/stat claims
COMMON_CAPS_ALLOWLIST = {
    # General
    "I", "AI", "OK", "FT", "HT", "MOTM", "VAR", "UCL", "FIFA", "UEFA", "TV", "VIP",
    # Club & stadium
    "Real", "Madrid", "Madridista", "Madridistas", "Hala", "Bernabeu", "Santiago",
    "Galacticos", "Galactico", "Blancos",
    # Competitions
    "La", "Liga", "Champions", "League", "El", "Clasico", "Derby", "Cup", "Cups",
    "Super", "Europa", "European", "Europe", "Supercopa", "Mundial", "World",
    "LaLiga", "Bundesliga", "Premier", "Serie", "Ligue",
    # Famous Real Madrid terms / moments
    "Remontada", "DNA", "Miracle", "Miracles", "Magic", "Magical",
    # Players (all-time / commonly referenced)
    "Ronaldo", "Messi", "Benzema", "Vinicius", "Bellingham", "Modric", "Kroos",
    "Casemiro", "Ramos", "Marcelo", "Bale", "Hazard", "Zidane", "Raul", "Morientes",
    "Ancelotti", "Klopp", "Guardiola", "Mourinho", "Xabi", "Alonso", "Pepe",
    "Carvajal", "Militao", "Rudiger", "Camavinga", "Tchouameni", "Valverde",
    "Rodrygo", "Asensio", "Vazquez", "Nacho", "Courtois", "Lunin",
    # Rival clubs (for banter)
    "Barcelona", "Barca", "Atletico", "Bayern", "City", "Liverpool", "Arsenal",
    "Chelsea", "United", "Juventus", "PSG", "Dortmund", "Inter", "Milan", "Ajax",
    "Sevilla", "Villarreal", "Sociedad",
    # Places
    "Lisbon", "Paris", "London", "Milan", "Rome", "Berlin", "Amsterdam",
    "Manchester", "Liverpool", "Anfield", "Wembley", "Cardiff", "Kyiv",
    # Time / calendar
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
    "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December",
    # Match terms
    "Pre", "Full", "Half", "Time", "Goal", "Goals", "Club", "King", "Kings",
    "White", "Whites", "Match", "Game", "Season", "Title", "Trophy", "Trophies",
    "Final", "Finals", "Semi", "Quarter", "Round", "Group", "Stage",
    # Social / banter
    "Twitter", "Facebook", "Instagram", "YouTube", "Reddit",
}

EMOJI_PATTERN = re.compile(
    "["
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\u2600-\u26FF"
    "\u2700-\u27BF"
    "]",
    flags=re.UNICODE,
)


@dataclass
class VerificationResult:
    passed: bool
    deterministic_issues: list[str] = field(default_factory=list)
    unsupported_claims: list[str] = field(default_factory=list)
    safety_issues: list[str] = field(default_factory=list)

    @property
    def all_issues(self) -> list[str]:
        return self.deterministic_issues + self.unsupported_claims + self.safety_issues


def count_emojis(text: str) -> int:
    return len(EMOJI_PATTERN.findall(text))


def count_hashtags(text: str) -> int:
    return len(re.findall(r"#\w+", text))


def run_deterministic_checks(post_text: str, facts_json: str) -> list[str]:
    """Run deterministic policy, formatting, and fact-grounding checks."""
    issues: list[str] = []
    stripped = post_text.strip()

    if len(stripped) < MIN_LENGTH:
        issues.append(f"Post too short ({len(stripped)} < {MIN_LENGTH} chars).")
    if len(stripped) > MAX_LENGTH:
        issues.append(f"Post too long ({len(stripped)} > {MAX_LENGTH} chars).")

    # Emoji & hashtag caps
    emoji_cnt = count_emojis(stripped)
    if emoji_cnt > MAX_EMOJIS:
        issues.append(f"Too many emojis ({emoji_cnt} > {MAX_EMOJIS}).")

    hashtag_cnt = count_hashtags(stripped)
    if hashtag_cnt > MAX_HASHTAGS:
        issues.append(f"Too many hashtags ({hashtag_cnt} > {MAX_HASHTAGS}).")

    # Banned phrases
    lower_text = stripped.lower()
    for phrase in BANNED_PHRASES:
        if phrase in lower_text:
            issues.append(f"Banned spam/betting phrase detected: '{phrase}'.")

    # English-only check (ignore hashtags and emojis; use detect_langs to tolerate Spanish club names)
    clean_for_lang = EMOJI_PATTERN.sub("", re.sub(r"#\w+", "", stripped)).strip()
    if len(clean_for_lang) >= 50:
        try:
            langs = detect_langs(clean_for_lang)
            en_prob = next((l.prob for l in langs if l.lang == "en"), 0.0)
            top_lang = langs[0].lang if langs else "unknown"
            top_prob = langs[0].prob if langs else 0.0
            # Only flag when top non-English language has high confidence (>= 0.70)
            # and English probability is negligible (< 0.10) to avoid false positives on short banter
            if en_prob < 0.10 and top_prob >= 0.70:
                issues.append(
                    f"Non-English language detected ({top_lang}); Page posts must be English."
                )
        except LangDetectException:
            pass

    # Number grounding check (strip hashtags first; match ordinals like 87th)
    text_no_tags = re.sub(r"#\w+", "", stripped)
    numbers = re.findall(r"\b(\d+)(?:st|nd|rd|th)?\b", text_no_tags)
    for num in numbers:
        if num not in ALLOWED_NUMBERS and not re.search(rf"\b{re.escape(num)}\b", facts_json):
            issues.append(f"Ungrounded number '{num}' not found in FACTS_PACKET.")

    # Mid-sentence proper noun check
    facts_lower = facts_json.lower()
    # Split into sentences and inspect words after the first word
    sentences = re.split(r"[.!?\n]+", text_no_tags)
    for sent in sentences:
        words = re.findall(r"\b[A-Z][a-zA-Z]{2,}\b", sent.strip())
        if not words:
            continue
        # Skip the very first word of a sentence (naturally capitalized)
        for word in words[1:]:
            if word in COMMON_CAPS_ALLOWLIST:
                continue
            if word.lower() not in facts_lower:
                issues.append(f"Ungrounded proper noun '{word}' not found in FACTS_PACKET.")

    return issues


class DraftVerifier:
    """Combines deterministic checks with Gemini temp=0 fact verification."""

    def __init__(self, gemini_client: Optional[GeminiClient] = None) -> None:
        self.gemini_client = gemini_client

    async def verify(
        self,
        post_text: str,
        facts_json: str,
        run_llm_verifier: bool = True,
    ) -> VerificationResult:
        det_issues = run_deterministic_checks(post_text, facts_json)
        unsupported: list[str] = []
        safety: list[str] = []

        if run_llm_verifier and self.gemini_client is not None:
            try:
                llm_res = await self.gemini_client.verify_claims(post_text, facts_json)
                if not llm_res.supported:
                    unsupported.extend(llm_res.unsupported_claims)
                safety.extend(llm_res.safety_issues)
            except Exception as exc:
                logger.warning("LLM verifier failed; relying on deterministic checks", error=str(exc))

        passed = not (det_issues or unsupported or safety)
        return VerificationResult(
            passed=passed,
            deterministic_issues=det_issues,
            unsupported_claims=unsupported,
            safety_issues=safety,
        )
