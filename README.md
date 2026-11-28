# Madridista AI 🤍👑

**Madridista AI** is an AI-assisted Facebook Page management daemon for an unofficial Real Madrid fan page.
It crafts humorous, passionate, and loyal content (pre-match hype, full-time banter, next-day reactions, standings snapshots, and rival takes) grounded **strictly** in real verified football facts.

Every single draft is routed to your private Telegram control room for explicit human approval before being published to your Facebook Page via the official Meta Graph API.

---

## ⚡ Key Highlights
- **100% Human Approval**: Nothing is published without an explicit tap on `Approve`.
- **Zero Hallucination Grounding**: All stats, scores, and match data come from a structured `FACTS_PACKET`.
- **Meta Policy & Originality Compliant**: No scraped images, no downloaded video footage, and no fake bait. Photos are accepted only from the Page owner.
- **Instant Kill Switch**: Send `/kill` in Telegram to halt all publishing immediately across server restarts.
- **Dual-Language Control Room**: Control room interface is in Somali (`so`) by default and English (`en`), while all published Facebook content is always in English.

---

## 🚀 Quick Start Guide (Non-Expert)

### 1. Prerequisites
- [Docker](https://docs.docker.com/get-docker/) & Docker Compose (or Python 3.12+).
- Telegram account.
- Facebook account with an Admin role on a Facebook Page.

### 2. Get Your API Keys
1. **Telegram Bot**:
   - Talk to [@BotFather](https://t.me/BotFather) on Telegram.
   - Send `/newbot`, choose a name and username.
   - Copy the API token provided.
   - Send any message to [@userinfobot](https://t.me/userinfobot) to get your numeric `OWNER_CHAT_ID`.
2. **football-data.org**:
   - Register a free account at [football-data.org](https://www.football-data.org/client/register).
   - Copy your free API token (`X-Auth-Token`).
3. **Google Gemini API**:
   - Visit [Google AI Studio](https://aistudio.google.com/).
   - Click **Get API key** and generate an API key.
4. **Facebook Page Access Token**:
   - Follow our step-by-step guide in [`docs/meta_token_guide.md`](docs/meta_token_guide.md) to generate a permanent Page token with `pages_manage_posts`, `pages_manage_engagement`, and `pages_read_user_engagement`.

---

### 3. Setup Configuration
Copy the example environment file:
```bash
cp .env.example .env
```
Fill in your credentials inside `.env`:
```env
DRY_RUN=true
LOG_LEVEL=INFO
APP_ENV=development

TELEGRAM_BOT_TOKEN=123456789:ABCdefGHIjklMNOpqrsTUVwxyz
OWNER_CHAT_ID=123456789
DEFAULT_LOCALE=so

GEMINI_API_KEY=AIzaSy...
GEMINI_MODEL=gemini-2.5-flash
FOOTBALL_DATA_API_KEY=a1b2c3d4...
FB_PAGE_ID=123456789012345
FB_PAGE_ACCESS_TOKEN=EAAB...
```

---

### 4. Run with Docker Compose
To build and start the service:
```bash
docker compose up -d
```
To view logs:
```bash
docker compose logs -f madridista-ai
```
To run tests locally:
```bash
pytest
```

---

## 📱 Telegram Control Room Commands
Only the authorized `OWNER_CHAT_ID` can interact with the bot:
- `/today` — View today's matches and pending drafts.
- `/queue` — List pending drafts waiting for approval.
- `/idea <text>` — Prompt the bot to draft variants based on your idea.
- `/facts <text>` — Add manual facts/notes to the upcoming match packet.
- `/match` — Manually log a match not covered by the free API (e.g. Copa del Rey).
- `/status` — View system health, quotas, and dry-run state.
- `/pause` — Temporarily suspend publishing.
- `/resume` — Resume publishing after pause or kill.
- `/kill` — Emergency Kill Switch: immediately stops all publishing across restarts.

---

## 🛡️ Troubleshooting & FAQs
- **What if a token expires?** Refer to [`docs/meta_token_guide.md`](docs/meta_token_guide.md) to re-exchange a long-lived Page token.
- **What if Facebook limits the Page?** Send `/kill` immediately in Telegram. Review [`docs/runbook.md`](docs/runbook.md).
- **First Week Operating Guide**: Read [`docs/first_week_guide.md`](docs/first_week_guide.md) for daily matchday best practices.
