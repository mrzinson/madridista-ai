"""Helper script to launch Cloudflare Quick Tunnel and automatically expose Madridista AI Dashboard via HTTPS."""

import os
import re
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CLOUDFLARED_EXE = BASE_DIR / "scripts" / "cloudflared.exe"
ENV_FILE = BASE_DIR / ".env"


def update_env_file(https_url: str) -> None:
    """Update or append DASHBOARD_PUBLIC_URL in .env file."""
    if not ENV_FILE.exists():
        return

    content = ENV_FILE.read_text(encoding="utf-8")
    if "DASHBOARD_PUBLIC_URL=" in content:
        content = re.sub(
            r"DASHBOARD_PUBLIC_URL=.*",
            f"DASHBOARD_PUBLIC_URL={https_url}",
            content,
        )
    else:
        content += f"\nDASHBOARD_PUBLIC_URL={https_url}\n"

    ENV_FILE.write_text(content, encoding="utf-8")
    print(f"✅ Updated .env: DASHBOARD_PUBLIC_URL={https_url}")


def main() -> None:
    if not CLOUDFLARED_EXE.exists():
        print("❌ cloudflared.exe not found in scripts/")
        sys.exit(1)

    print("🚀 Starting Cloudflare Tunnel for http://localhost:8080...")
    cmd = [str(CLOUDFLARED_EXE), "tunnel", "--url", "http://localhost:8080"]

    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    url_found = None
    try:
        while True:
            line = process.stdout.readline()  # type: ignore[union-attr]
            if not line:
                break
            # Look for trycloudflare.com link
            match = re.search(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com", line)
            if match and not url_found:
                url_found = match.group(0)
                print("\n" + "=" * 60)
                print(f"🎉 LIVE TELEGRAM MINI APP HTTPS LINK:")
                print(f"👉 {url_found}")
                print("=" * 60 + "\n")
                update_env_file(url_found)
                print("📱 Hadda dib u bilow bot-kaaga ama Telegram ku qor /dashboard!")
                print("Tunnel is running... (Press Ctrl+C to close)\n")
    except KeyboardInterrupt:
        print("\nStopping Cloudflare Tunnel...")
        process.terminate()


if __name__ == "__main__":
    main()
