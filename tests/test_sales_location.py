import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import requests
from bs4 import BeautifulSoup

from history import analysis_storage as storage
from matching.deduplicate import deduplicera
from notifications.sales_location import sales_location
from reporting import daily_market_report as report
from scoring.score import formatera_notis
from sources import bilweb_scraper, bytbil_parser, bytbil
from sources.wayke_public import parse_hit
from sources.wayke import _tolka_titel
from config import BILAR


class SalesLocationTests(unittest.TestCase):
    def test_finding_email_displays_dealer_and_city_and_handles_missing_fields(self):
        car = {"modell": "v60", "variant": "T6 AWD", "arsmodell": 2024,
               "miltal": 5000, "annonspris": 400000, "dealer": "Testbil", "plats": "Göteborg"}
        text = formatera_notis(car, {"marknadsvarde": 460000, "diff": 60000}, 80)
        self.assertIn("Försäljningsställe: Testbil · Göteborg", text)
        self.assertEqual(sales_location({"plats": "Göteborg"}), "Försäljningsort: Göteborg")
        self.assertEqual(sales_location({"dealer": "Testbil"}), "Försäljningsställe: Testbil")
        for car in ({}, {"dealer": None, "plats": "nan"}, {"dealer": {}, "plats": 123}):
            self.assertEqual(sales_location(car), "")
        self.assertEqual(sales_location({"dealer": " Testbil\n AB ", "plats": " Göteborg "}),
                         "Försäljningsställe: Testbil AB · Göteborg")

    def test_wayke_public_fields_reach_the_car_record(self):
        hit = json.loads((Path(__file__).parent / "fixtures/wayke_public_hit.json").read_text())
        card = parse_hit(hit, BILAR[0], 2023)
        car = _tolka_titel(BILAR[0], card["titel"], card["plats"], card["dealer"])
        self.assertIsNotNone(car)
        self.assertEqual(car["dealer"], "Riddermark Bil Västerås")
        self.assertEqual(car["plats"], "Västerås")

    def test_bilweb_reads_current_seller_block_without_using_similar_ads(self):
        product = {"@type": ["Product", "Car"], "offers": {"seller": {"name": "Testbil"}}}
        html = ('<html><p>Kontantpris 479 900 kr</p><p>Mätarställning</p><p>2 988 mil</p>'
                '<script type="application/ld+json">' + json.dumps(product) + '</script>'
                '<div><h3><a href="/bilhandlare/testbil">Testbil</a></h3>'
                '<p><span>Kungsängen</span><span>-</span><span>20 Okt</span></p></div>'
                '<aside><h3>Annan handlare</h3><p>Malmö</p></aside></html>')
        response = requests.Response()
        response.status_code = 200
        response.url = "https://example.test/123"
        response._content = html.encode()
        response.encoding = "utf-8"
        response.headers["Content-Type"] = "text/html"
        with patch.object(bilweb_scraper.requests, "get", return_value=response):
            car = bilweb_scraper.hamta_pris_mil_fran_detaljsida(response.url)
        self.assertEqual((car["dealer"], car["plats"]), ("Testbil", "Kungsängen"))
        self.assertEqual(bilweb_scraper._saljare_fran_detaljsida(BeautifulSoup(html, "html.parser"), []),
                         {"dealer": None, "plats": None})

    def test_bytbil_reads_city_from_matching_card_and_dealer_from_product(self):
        product = {"id": "19579493", "name": "Volvo V60 Recharge T6 AWD 350hk", "price": "379900", "year": 2024,
                   "dimension7": "Moberg Bil Hisingen"}
        html = ('<div data-model-id="19579493"><a href="/car-19579493">Volvo V60</a>'
                '<p class="uk-text-truncate">2024 | 6 662 mil | GÖTEBORG</p></div>'
                '<div data-model-id="11111111"><a href="/car-11111111">Volvo V60</a>'
                '<p class="uk-text-truncate">2024 | 7 000 mil | MALMÖ</p></div>')
        metadata = bytbil_parser._hitta_annonsmetadata(BeautifulSoup(html, "html.parser"))
        enriched = bytbil_parser._berika_produkt_med_metadata(product, metadata)
        ad = bytbil_parser.produkt_till_annons(enriched)
        self.assertEqual((ad["dealer"], ad["plats"]), ("Moberg Bil Hisingen", "GÖTEBORG"))
        car = bytbil._skapa_bil(BILAR[0], ad)
        self.assertIsNotNone(car)
        self.assertEqual((car["dealer"], car["plats"]), (ad["dealer"], ad["plats"]))

    def test_deduplication_preserves_complete_seller_pair_from_same_ad(self):
        car = {"modell": "v60", "variant": "T6 AWD", "arsmodell": 2024, "miltal": 5000,
               "annonspris": 400000, "regnr": "ABC123"}
        ads = [dict(car, kalla="bilweb", url="https://example.test/one", dealer="Testbil"),
               dict(car, kalla="wayke", url="https://example.test/two", dealer="Annan filial", plats="Göteborg")]
        merged = deduplicera(ads)
        self.assertEqual(len(merged), 1)
        self.assertEqual((merged[0]["dealer"], merged[0]["plats"]), ("Annan filial", "Göteborg"))

    def test_seller_survives_history_and_report_finding_selection(self):
        car = {"modell": "v60", "variant": "T6 AWD", "arsmodell": 2024, "miltal": 5000,
               "annonspris": 400000, "dealer": "Testbil", "plats": "Göteborg"}
        with tempfile.TemporaryDirectory() as directory, patch.object(storage, "HISTORIK_KATALOG", directory), patch.object(storage, "_migrera_legacy"), patch.object(storage, "resolve_vehicle_id", return_value="car"), patch.object(storage, "canonical_vehicle_id", side_effect=lambda x: x):
            storage.spara_annonsobservation(car)
            row = json.loads(next(Path(directory).glob("*.jsonl")).read_text())
        value = {"niva": "FYND", "marknadsvarde": 460000, "diff": 60000, "fyndmarginal_kr": 50000}
        with patch.object(report, "_annonsobservationer", return_value=[row]), patch.object(report, "_varderingar", return_value=[]), patch.object(report, "_fyndfeedback", return_value=[]), patch.object(report, "canonical_vehicle_id", side_effect=lambda x: x), patch.object(report, "model_metadata", return_value={"model_type":"random_forest","calibration": {"version": 1}}), patch.object(report, "_hamta_ml_borpris", return_value=460000), patch.object(report, "berakna_fynd", return_value=value), patch.object(report, "berakna_fyndscore", return_value=80):
            findings = report._fynd(row["tid"][:10])
        self.assertEqual(len(findings), 1)
        self.assertEqual((findings[0]["dealer"], findings[0]["plats"]), ("Testbil", "Göteborg"))
        changes = {"antal_idag": 1, "antal_igar": 1, "nya": [row], "prisandringar": [], "forsvunna": []}
        trends = {"upp": [], "ned": [], "stabil": 0, "otillrackligt": 0}
        with patch.object(report, "model_metadata", return_value={}):
            text = report._bygg_rapport(row["tid"][:10], changes, findings, trends)
        self.assertEqual(text.count("Försäljningsställe: Testbil · Göteborg"), 2)
