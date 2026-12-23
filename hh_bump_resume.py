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


def save_debug(page: Any, reason: str) -> None:
    log(f"Сохраняю диагностику ({reason})...")
    try:
        log(f"Title: {page.title()}")
        text = page.locator("body").inner_text(timeout=5000)
        snippet = " ".join(text.split())[:800]
        log(f"1Текст страницы: {snippet}")
    except Exception as exc:
        log(f"Не удалось прочитать текст страницы: {exc}")

    try:
        page.screenshot(path="debug.png", full_page=True)
        log("Скриншот сохранён в debug.png")
    except Exception as exc:
        log(f"Не удалось сохранить скриншот: {exc}")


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
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        context.add_cookies(cookies)

        page = context.new_page()
        page.set_default_timeout(TIMEOUT_MS)

        try:
            log(f"Открываю {TARGET_URL}")
            page.goto(TARGET_URL, wait_until="domcontentloaded")
            time.sleep(3)
            log(f"Итоговый URL: {page.url}")
            log(f"Title страницы: {page.title()}")

            if "login" in page.url or "account/login" in page.url:
                save_debug(page, "redirect_to_login")
                return 2

            # Пробуем несколько вариантов поиска кнопки
            selectors = [
                page.locator('button[data-qa*="resume-update-button"]', has_text=BUTTON_TEXT).first,
                page.get_by_role("button", name=BUTTON_TEXT).first,
                page.get_by_text(BUTTON_TEXT, exact=True).first,
            ]

            button = None
            for loc in selectors:
                try:
                    loc.wait_for(state="visible", timeout=8000)
                    button = loc
                    break
                except PlaywrightTimeoutError:
                    continue

            if button is None:
                body_text = page.locator("body").inner_text(timeout=5000).lower()
                if any(k in body_text for k in ("сможете поднять", "поднимать можно", "через ")):
                    log("Похоже, действует кулдаун поднятия резюме.")
                    save_debug(page, "cooldown")
                    return 0

                save_debug(page, "button_not_found")
                return 1

            if not button.is_enabled():
                log("Кнопка «Поднять в поиске» недоступна (кулдаун).")
                save_debug(page, "button_disabled")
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