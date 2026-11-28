# Madridista AI — First Week Operating Guide

Welcome to your first week operating the **Madridista AI** Facebook Page!
This checklist helps you establish a smooth rhythm, maintain high quality, and safeguard your Page reputation.

---

## 📅 Day 1: Smoke Testing in DRY_RUN Mode
1. **Verify DRY_RUN is active**: Check your `.env` contains `DRY_RUN=true`.
2. **Interact with Telegram Bot**:
   - Send `/today` to check today's match fixtures.
   - Send `/idea We need to talk about Arda Güler's passing vision.`
   - Review the 3 generated variants (A, B, C).
   - Test the buttons: Tap **Edit**, modify a sentence, attach a photo you took yourself, and tap **Approve**.
3. **Verify the logs**: Confirm that `app.main` logged the simulated publish event with zero errors.

---

## 📅 Day 2: Going Live on a Real Madrid Matchday
1. Set `DRY_RUN=false` in `.env` and restart the bot: `docker compose restart`.
2. **Pre-Match Draft (~3 hours before kickoff)**:
   - When the pre-match draft arrives in Telegram, review the tone and facts.
   - Make sure no lineup rumors are treated as confirmed facts.
   - Tap **Approve** (or schedule for 90 minutes before kickoff).
3. **Full-Time Draft (Post-Match)**:
   - Within 5 minutes of final whistle, the draft arrives with the confirmed scoreline.
   - Select the funniest or most passionate variant and tap **Approve**.

---

## 📅 Day 3: Originality & Meta Policy Check
- **Never upload images from Google, news outlets, or Twitter.** Meta's algorithm actively penalizes unoriginal media.
- Only attach your own photos, your own stadium snapshots, or clean text-only posts.
- Ensure the Page bio clearly states: *"Unofficial Real Madrid fan page. AI-assisted content."*

---

## 📅 Day 4: Comment Moderation Workflow
- Madridista AI polls comments every 5 minutes on posts from the last 7 days.
- When a comment draft arrives in Telegram:
  - Check the classification tag (`[praise]`, `[banter]`, `[question]`).
  - Spam and abuse are automatically flagged without reply drafts.
  - Approve friendly banter; reject or skip any comment you are unsure about.
  - Remember: Only 1 reply per comment is ever sent.

---

## 📅 Day 5: Weekly Table Snapshot & General Football Takes
- Weekly standings snapshot will trigger on Monday morning.
- For matches involving rivals (Barcelona, Atletico Madrid, Man City):
  - Check that any Real Madrid connection is factual and natural, not forced.
  - Keep it witty and sportive; avoid toxic insults.

---

## ⚠️ What to Watch For
- **Scorer names**: If football-data free tier does not provide scorers, the model will not guess them unless you provided them via `/facts`.
- **Facebook Rate Limits**: Never exceed 4 posts per day and keep a minimum 90-minute gap between posts.
- **Immediate Pause**: If anything looks off, send `/pause` or `/kill` in Telegram immediately.
