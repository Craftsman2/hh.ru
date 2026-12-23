from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent
COOKIES_FILE = Path(os.getenv("HH_COOKIES_FILE", str(BASE_DIR / "hh.ru_cookies.txt")))
TARGET_URL = os.getenv(
    "HH_TARGET_URL",
    "https://hh.ru/applicant/profile/me"
    "?hhtmFrom=vacancy_search_list&hhtmFromLabel=header",
)
BUTTON_TEXT = "Поднять в поиске"
TIMEOUT_MS = int(os.getenv("HH_TIMEOUT_MS", "25000"))


def log(msg: str) -> None:
    print(f"[hh-actions] {msg}", flush=True)


def _normalize_same_site(value: Any) -> str:
    if not value:
        return "Lax"
    s = str(value).strip().lower()
    if s in ("strict", "lax", "none", "no_restriction"):
        return "None" if s in ("none", "no_restriction") else s.capitalize()
    return "Lax"


def load_cookies(cookies_path: Path) -> list[dict[str, Any]]:
    if not cookies_path.exists():
        raise FileNotFoundError(f"Файл cookie не найден: {cookies_path.resolve()}")

    raw = cookies_path.read_text(encoding="utf-8").strip()
    if not raw:
        raise ValueError(f"Файл cookie пуст: {cookies_path.resolve()}")

    cookies: list[dict[str, Any]] = []

    if raw.startswith("["):
        data = json.loads(raw)
        for item in data:
            cookie: dict[str, Any] = {
                "name": item["name"],
                "value": item["value"],
                "domain": item.get("domain", ".hh.ru"),
                "path": item.get("path", "/"),
                "httpOnly": bool(item.get("httpOnly", False)),
                "secure": bool(item.get("secure", True)),
                "sameSite": _normalize_same_site(item.get("sameSite")),
            }
            expires = item.get("expirationDate", item.get("expires"))
            if expires is not None:
                try:
                    exp_num = float(expires)
                    if exp_num > 0:
                        cookie["expires"] = exp_num
                except (TypeError, ValueError):
                    pass
            cookies.append(cookie)
        return cookies

    for line in raw.splitlines():
        line = line.strip()
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        http_only = False
        if line.startswith("#HttpOnly_"):
            http_only = True
            line = line[len("#HttpOnly_") :]

        parts = line.split("\t")
        if len(parts) < 7:
            continue

        domain, _, path, secure, expires, name, value = parts[:7]
        cookie = {
            "name": name,
            "value": value,
            "domain": domain,
            "path": path or "/",
            "httpOnly": http_only,
            "secure": secure.upper() == "TRUE",
            "sameSite": "Lax",
        }
        try:
            exp_num = float(expires)
            if exp_num > 0:
                cookie["expires"] = exp_num
        except ValueError:
            pass
        cookies.append(cookie)

    if not cookies:
        raise ValueError("Не удалось распарсить ни одной cookie из файла.")

    return cookies


def main() -> int:
    log(f"Загружаю cookies из {COOKIES_FILE}")
    cookies = load_cookies(COOKIES_FILE)
    log(f"Cookies загружено: {len(cookies)}")

    headless = os.getenv("HEADLESS", "true").strip().lower() in ("1", "true", "yes", "on")

    with sync_playwright() as p:
        log("Запускаю Chromium...")
        browser = p.chromium.launch(
            headless=headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        context = browser.new_context(
            viewport={"width": 1366, "height": 900},
            locale="ru-RU",
        )
        context.add_cookies(cookies)

        page = context.new_page()
        page.set_default_timeout(TIMEOUT_MS)

        try:
            log(f"Открываю {TARGET_URL}")
            page.goto(TARGET_URL, wait_until="domcontentloaded")
            log(f"Итоговый URL: {page.url}")

            if "login" in page.url or "account/login" in page.url:
                log("Сессия не авторизована (редирект на вход).")
                return 2

            button = page.locator(
                'button[data-qa*="resume-update-button"]',
                has_text=BUTTON_TEXT,
            ).first

            try:
                button.wait_for(state="visible", timeout=TIMEOUT_MS)
            except PlaywrightTimeoutError:
                button = page.get_by_role("button", name=BUTTON_TEXT).first
                button.wait_for(state="visible", timeout=TIMEOUT_MS)

            if not button.is_enabled():
                log("Кнопка «Поднять в поиске» недоступна (возможно, кулдаун).")
                return 0

            button.scroll_into_view_if_needed()
            button.click()
            time.sleep(3)
            log("Нажали «Поднять в поиске».")
            return 0
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())