"""Meta Graph API v21.0 helper to generate Permanent Page Access Tokens for 7 Facebook Pages."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

GRAPH_URL = "https://graph.facebook.com/v21.0"


def main() -> None:
    app_id = os.getenv("FB_APP_ID") or input("FB_APP_ID: ").strip()
    app_secret = os.getenv("FB_APP_SECRET") or input("FB_APP_SECRET: ").strip()
    short_user_token = input("Paste Short-Lived User Access Token from Graph API Explorer: ").strip()

    # 1. Exchange for Long-Lived User Token
    resp = requests.get(
        f"{GRAPH_URL}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": short_user_token,
        },
        timeout=30,
    )
    resp.raise_for_status()
    long_user_token = resp.json()["access_token"]

    # 2. Fetch all managed pages (Page tokens derived from a long-lived user token are permanent)
    pages_resp = requests.get(
        f"{GRAPH_URL}/me/accounts",
        params={"access_token": long_user_token, "limit": 100},
        timeout=30,
    )
    pages_resp.raise_for_status()
    pages = pages_resp.json().get("data", [])

    print("\n=== Found Facebook Pages (Permanent Tokens) ===\n")
    for p in pages:
        print(f"Name: {p.get('name')}")
        print(f"  PAGE_ID={p.get('id')}")
        print(f"  PAGE_ACCESS_TOKEN={p.get('access_token')}\n")


if __name__ == "__main__":
    main()
