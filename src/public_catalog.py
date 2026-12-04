"""Refresh Scout's official catalog sources outside the web request path."""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser


AGENT = "FoodSupplierScout"
MAX_BYTES = 2 * 1024 * 1024
MAX_AGE = timedelta(hours=48)
PRODUCT = "Товар в каталоге"
DELIVERY = "Условия доставки"
MINIMUM = "Минимальный заказ"


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    city: str
    category: str
    product_url: str
    product_pattern: str
    delivery_url: str
    delivery_pattern: str
    minimum_pattern: str = ""
    contact_url: str = ""
    product_label: str = ""


SOURCES = (
    Source(
        "public-vkusnye-traditsii", "Вкусные традиции", "Екатеринбург",
        "Мультикатегорийные продукты (HoReCa)",
        "https://expoopt.ru/kruassany", r"Замороженные круассаны",
        "https://expoopt.ru/dostavka-i-oplata",
        r"Мы можем доставить заказ по Екатеринбургу и Свердловской области[^.!?]{0,140}[.!?]",
        contact_url="https://expoopt.ru/kruassany",
    ),
    Source(
        "public-zilantia", "Зилантия", "Казань", "Мясо, сыры и молочная группа",
        "https://zilantia.ru/page72733869.html", r"Бедро куриное оптом в Казани",
        "https://zilantia.ru/",
        r"Поставляем мясо и продукты питания для заведений HoReCa г\.\s*Казани\.",
        r"Минимальный заказ (?P<amount>\d[\d ]*)\s+рублей",
        "https://zilantia.ru/contacts/",
    ),
    Source(
        "public-uralpaksistem", "Уралпаксистем Плюс", "Екатеринбург",
        "Упаковка для доставки еды",
        "https://gofra66.ru/korobki-dlia-pitctcy/", r"\(300\s*[хx×]\s*300\s*[хx×]\s*40\)\s*бур\b",
        "https://gofra66.ru/korobki-dlia-pitctcy/",
        r"Бесплатно доставим заказ от 1\s*000\s*шт\.?\s+по г\.\s*Екатеринбургу\.",
        contact_url="https://gofra66.ru/korobki-dlia-pitctcy/",
        product_label="Коробки для пиццы 300 × 300 × 40 мм, бурый картон",
    ),
)


class PageText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ignored = None
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if self.ignored is None and tag in {"script", "style", "noscript"}:
            self.ignored = tag

    def handle_endtag(self, tag):
        if self.ignored == tag:
            self.ignored = None

    def handle_data(self, data):
        if self.ignored is None:
            self.parts.append(data)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def catalog_path() -> Path:
    default = Path(__file__).resolve().parents[1] / "state" / "supplier-catalog.sqlite3"
    return Path(os.environ.get("SCOUT_CATALOG_DB", default))


def fetch(url: str, *, html: bool = True) -> str:
    request = Request(url, headers={"User-Agent": AGENT, "Accept": "text/html" if html else "text/plain"})
    with build_opener(NoRedirect()).open(request, timeout=15) as response:
        if html and response.headers.get_content_type() != "text/html":
            raise ValueError("unexpected page content type")
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("response exceeds size limit")
        return data.decode(response.headers.get_content_charset() or "utf-8", errors="replace")


def page_text(html: str) -> str:
    parser = PageText()
    parser.feed(html)
    parser.close()
    return " ".join(" ".join(parser.parts).split())


def collect(source: Source) -> dict:
    parts = urlsplit(source.product_url)
    robots = RobotFileParser()
    try:
        robots.parse(fetch(f"{parts.scheme}://{parts.netloc}/robots.txt", html=False).splitlines())
    except HTTPError as exc:
        if exc.code not in (404, 410):
            raise
        robots.parse([])

    def checked_page(url):
        page = urlsplit(url)
        if (page.scheme, page.netloc) != (parts.scheme, parts.netloc) or not robots.can_fetch(AGENT, url):
            raise ValueError("page outside allowed source or denied by robots.txt")
        time.sleep(max(1, robots.crawl_delay(AGENT) or 0))
        return page_text(fetch(url))

    product = checked_page(source.product_url)
    delivery = product if source.delivery_url == source.product_url else checked_page(source.delivery_url)
    contacts = product if source.contact_url == source.product_url else ""
    if source.contact_url and not contacts:
        try:
            contacts = checked_page(source.contact_url)
        except (OSError, ValueError, LookupError) as exc:
            logging.warning("%s: optional contacts unavailable: %s", source.id, exc)
    return parse_source(source, product, delivery, contacts)


def parse_source(source: Source, product_text: str, delivery_text: str, contact_text: str = "") -> dict:
    product = re.search(source.product_pattern, product_text, re.I)
    delivery = re.search(source.delivery_pattern, delivery_text, re.I)
    if not product or not delivery:
        raise ValueError("product or regional delivery evidence missing")

    sources = {PRODUCT: source.product_url, DELIVERY: source.delivery_url}
    evidence = {PRODUCT: product[0], DELIVERY: delivery[0]}
    site = urlsplit(source.product_url)
    profile = {
        "id": source.id, "name": source.name, "city": source.city, "category": source.category,
        "subcategories": [source.product_label or product[0]], "supplier_type": "Оптовый поставщик",
        "delivery_terms": delivery[0], "sources": sources, "source_evidence": evidence,
        "contacts": {"website": f"{site.scheme}://{site.netloc}/", "source_url": source.product_url, "source_name": PRODUCT},
        "risks": ["Уточнить цену, наличие и условия доставки для вашей партии."],
        "data_origin": "public_catalog",
    }
    if source.minimum_pattern and (minimum := re.search(source.minimum_pattern, delivery_text, re.I)):
        sources[MINIMUM], evidence[MINIMUM] = source.delivery_url, minimum[0]
        profile.update(moq_text=minimum[0], moq_rub_estimate=int(minimum["amount"].replace(" ", "")))
    if match := re.search(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", contact_text, re.I):
        profile["contacts"].update(email=match[0], source_url=source.contact_url, source_name="Контакты поставщика")
    return profile


def refresh_catalog(path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    failures = 0
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS public_suppliers (
                    id TEXT PRIMARY KEY, profile TEXT, checked_at TEXT,
                    attempted_at TEXT NOT NULL, failed INTEGER NOT NULL
                )
            """)
        for source in SOURCES:
            attempted_at = datetime.now(timezone.utc).isoformat()
            try:
                profile = json.dumps(collect(source), ensure_ascii=False)
            except (OSError, ValueError, LookupError) as exc:
                failures += 1
                profile = None
                logging.warning("%s: %s", source.id, exc)
            else:
                logging.info("%s: product and delivery checked", source.id)
            with db:
                db.execute("""
                    INSERT INTO public_suppliers VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        profile = COALESCE(excluded.profile, public_suppliers.profile),
                        checked_at = COALESCE(excluded.checked_at, public_suppliers.checked_at),
                        attempted_at = excluded.attempted_at,
                        failed = excluded.failed
                    WHERE excluded.attempted_at >= public_suppliers.attempted_at
                """, (source.id, profile, datetime.now(timezone.utc).isoformat() if profile else None,
                      attempted_at, profile is None))
    return failures


def read_public_catalog(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    cutoff = (datetime.now(timezone.utc) - MAX_AGE).isoformat()
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1)) as db:
            rows = db.execute("SELECT profile, checked_at, failed FROM public_suppliers WHERE profile IS NOT NULL").fetchall()
    except sqlite3.Error:
        logging.exception("Failed to read the public supplier catalog")
        return []
    return [dict(json.loads(profile), verified_date=checked_at, source_stale=bool(failed) or checked_at < cutoff)
            for profile, checked_at, failed in rows]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=catalog_path())
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(bool(refresh_catalog(args.database)))
