from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from src.models import SupplierProfile
from src.public_catalog import SOURCES, collect, page_text, parse_source, read_public_catalog, refresh_catalog
from src.scoring import filter_suppliers


PAGES = (
    ("<title>Замороженные круассаны</title><script>noise</script>",
     "Мы можем доставить заказ по Екатеринбургу и Свердловской области в зависимости от объема поставки."),
    ("<h1>Бедро куриное оптом в Казани</h1>",
     "Минимальный заказ 10&nbsp;000 рублей. Поставляем мясо и продукты питания для заведений HoReCa г.Казани."),
    ("<h1>Коробки для пиццы</h1><td>(300х300х40) бур</td>",
     "Бесплатно доставим заказ от 1&nbsp;000 шт по г. Екатеринбургу."),
)


class TestPublicCatalog(TestCase):
    def test_refresh_updates_once_and_preserves_a_failed_source(self):
        profiles = {source.id: parse_source(source, *map(page_text, pages)) for source, pages in zip(SOURCES, PAGES)}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.sqlite3"
            self.assertEqual(read_public_catalog(path), [])
            with patch("src.public_catalog.collect", side_effect=lambda source: profiles[source.id]):
                self.assertEqual(refresh_catalog(path), 0)
                self.assertEqual(refresh_catalog(path), 0)
            first = {profile["id"]: profile for profile in read_public_catalog(path)}
            self.assertEqual(len(first), 3)
            croissants, chicken, boxes = SOURCES
            self.assertEqual(first[chicken.id]["moq_rub_estimate"], 10_000)
            self.assertIsNotNone(datetime.fromisoformat(first[chicken.id]["verified_date"]).tzinfo)

            with patch("src.public_catalog.collect", side_effect=[TimeoutError("test timeout"), profiles[chicken.id], profiles[boxes.id]]):
                self.assertEqual(refresh_catalog(path), 1)
            after = {profile["id"]: profile for profile in read_public_catalog(path)}
            self.assertEqual(after[croissants.id], dict(first[croissants.id], source_stale=True))
            self.assertFalse(after[chicken.id]["source_stale"])

            suppliers = [SupplierProfile.model_validate(profile) for profile in after.values()]
            for query, source in (("круассаны", croissants), ("куриное бедро", chicken)):
                matches = filter_suppliers(suppliers, "Все категории", source.city, query, False, False)
                self.assertEqual([supplier.id for supplier in matches], [source.id])
            self.assertEqual(filter_suppliers(suppliers, "Все категории", "Казань", "филе куриное", False, False), [])

    def test_exact_pizza_box_from_one_page_with_regional_shipping(self):
        source = SOURCES[2]
        robots = "User-agent: *\nCrawl-delay: 40\n"
        page = " ".join(PAGES[2]) + " info@fixture.example"
        with patch("src.public_catalog.fetch", side_effect=[robots, page]) as fetch, patch("src.public_catalog.time.sleep") as sleep:
            profile = SupplierProfile.model_validate(collect(source))
        sleep.assert_called_once_with(40)
        self.assertEqual(fetch.call_count, 2)
        self.assertIn("1 000", profile.delivery_terms)
        self.assertIsNone(profile.moq_text)
        self.assertEqual(profile.sources["Товар в каталоге"], source.product_url)
        cheese = SupplierProfile(id="cheese", name="Сыр", city=source.city, category="Мясо, сыры и молочная группа",
                                 subcategories=["Сыр для пиццы"])
        for query in ("коробки для пиццы 300 мм", "коробка для пиццы 300x300x40мм"):
            self.assertEqual(filter_suppliers([profile, cheese], "Все категории", source.city, query, False, False), [profile])
        for query in ("коробки для пиццы 330 мм", "коробка для пиццы 300×300×60 мм"):
            self.assertEqual(filter_suppliers([profile], source.category, source.city, query, False, False), [])
        self.assertEqual(filter_suppliers([profile], source.category, "Казань", "коробки для пиццы", False, False), [])

    def test_refuses_missing_delivery_and_robots_denial(self):
        with self.assertRaisesRegex(ValueError, "regional delivery"):
            parse_source(SOURCES[0], page_text(PAGES[0][0]), "Самовывоз")
        with patch("src.public_catalog.fetch", return_value="User-agent: *\nDisallow: /\n") as fetch:
            with self.assertRaisesRegex(ValueError, "robots.txt"):
                collect(SOURCES[0])
            fetch.assert_called_once_with("https://expoopt.ru/robots.txt", html=False)

    def test_sales_email_points_to_contact_page(self):
        source = SOURCES[1]
        profile = parse_source(source, *map(page_text, PAGES[1]), "Отдел продаж office@zilantia.ru")
        self.assertEqual(profile["contacts"]["email"], "office@zilantia.ru")
        self.assertEqual(profile["contacts"]["source_url"], source.contact_url)
        self.assertEqual(profile["sources"]["Товар в каталоге"], source.product_url)
