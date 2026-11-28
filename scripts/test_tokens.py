"""CLI tool to verify validity and permissions of all configured API tokens."""

import asyncio
import httpx
from app.config import settings
from app.logging_conf import get_logger, setup_logging

logger = get_logger("madridista.token_verifier")


async def verify_telegram(token: str) -> bool:
    """Verify Telegram Bot Token."""
    if not token or token == "your_bot_token_from_botfather":
        logger.warning("Telegram Bot Token is not configured")
        return False
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.get(f"https://api.telegram.org/bot{token}/getMe")
            if resp.status_code == 200 and resp.json().get("ok"):
                bot_user = resp.json().get("result", {}).get("username")
                logger.info("Telegram Bot Token valid", bot=bot_user)
                return True
            logger.error("Telegram Bot Token invalid", status=resp.status_code)
            return False
        except Exception as exc:
            logger.error("Telegram check failed", error=str(exc))
            return False


async def verify_football_data(token: str) -> bool:
    """Verify football-data.org token."""
    if not token or token == "your_football_data_token":
        logger.warning("football-data API token is not configured")
        return False
    async with httpx.AsyncClient() as client:
        try:
            headers = {"X-Auth-Token": token}
            resp = await client.get(
                "https://api.football-data.org/v4/competitions/PD", headers=headers
            )
            if resp.status_code == 200:
                logger.info("football-data.org token valid (La Liga accessible)")
                return True
            logger.error("football-data.org token failed", status=resp.status_code)
            return False
        except Exception as exc:
            logger.error("football-data check failed", error=str(exc))
            return False


async def verify_facebook(page_id: str, access_token: str, version: str) -> bool:
    """Verify Facebook Page Access Token."""
    if not page_id or not access_token or access_token == "your_long_lived_page_access_token":
        logger.warning("Facebook credentials not configured")
        return False
    async with httpx.AsyncClient() as client:
        try:
            url = f"https://graph.facebook.com/{version}/{page_id}?fields=id,name&access_token={access_token}"
            resp = await client.get(url)
            if resp.status_code == 200:
                name = resp.json().get("name")
                logger.info("Facebook Page Token valid", page_name=name, page_id=page_id)
                return True
            logger.error("Facebook token check failed", status=resp.status_code, body=resp.text)
            return False
        except Exception as exc:
            logger.error("Facebook check exception", error=str(exc))
            return False


async def main() -> None:
    setup_logging(log_level="INFO", app_env="development")
    logger.info("Verifying all service credentials...")
    await verify_telegram(settings.telegram_bot_token)
    await verify_football_data(settings.football_data_api_key)
    await verify_facebook(
        settings.fb_page_id, settings.fb_page_access_token, settings.fb_graph_version
    )


if __name__ == "__main__":
    asyncio.run(main())
