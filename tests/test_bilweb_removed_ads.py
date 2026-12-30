import unittest
from unittest.mock import patch

import requests

from sources import bilweb_scraper as scraper
from sources.errors import SourceFetchError


REMOVED = "https://bilweb.se/stockholms-lan/volvo-v60-t6-plus-dark-nordic-edition-2025-kombi-506188"
ACTIVE = "https://bilweb.se/stockholms-lan/volvo-v60-t6-awd-2025-kombi-506189"
SEARCH = "https://bilweb.se/sok/volvo/v60"
CAR_HTML = "<html><p>Kontantpris 479 900 kr</p><p>Mätarställning</p><p>2 988 mil</p></html>"
SEARCH_HTML = '<html><title>Volvo V60 till salu</title><h1>Volvo V60</h1><a href="/annan-bil-123456">Annan bil</a></html>'


def response(url=SEARCH, html=SEARCH_HTML, status=200, redirect_status=301):
    result = requests.Response()
    result.url = url
    result.status_code = status
    result._content = html.encode()
    result.encoding = "utf-8"
    result.headers["Content-Type"] = "text/html"
    if redirect_status is not None:
        redirect = requests.Response()
        redirect.status_code = redirect_status
        redirect.url = REMOVED
        result.history = [redirect]
    return result


class BilwebRemovedAdsTests(unittest.TestCase):
    def test_permanent_redirect_to_own_model_search_skips_removed_ad(self):
        with patch.object(scraper.requests, "get", return_value=response()):
            self.assertIsNone(scraper.hamta_pris_mil_fran_detaljsida(REMOVED))

    def test_unknown_redirects_and_still_listed_ads_stop_collection(self):
        cases = [response(url="https://bilweb.se/"), response(url="https://bilweb.se/sok/bmw/330"),
                 response(url="https://example.test/sok/volvo/v60"),
                 response(html=SEARCH_HTML.replace("<h1>Volvo V60</h1>", "<h1>Fel sida</h1>")),
                 response(redirect_status=302), response(redirect_status=None),
                 response(html=SEARCH_HTML.replace("</html>", f'<a href="{REMOVED}">Finns kvar</a></html>')),
                 response(url=SEARCH+"?ad=-506188")]
        for result in cases:
            with self.subTest(url=result.url, history=result.history), patch.object(scraper.requests, "get", return_value=result):
                with self.assertRaises(SourceFetchError):
                    scraper.hamta_pris_mil_fran_detaljsida(REMOVED)

    def test_http_and_challenge_errors_cannot_be_classified_as_removed(self):
        for result in [response(status=status) for status in (403, 404, 429, 500, 503)] + [response(html='<html><title>Just a moment...</title><h1>Volvo V60</h1></html>')]:
            with self.subTest(status=result.status_code), patch.object(scraper.requests, "get", return_value=result):
                with self.assertRaises(SourceFetchError):
                    scraper.hamta_pris_mil_fran_detaljsida(REMOVED)

    def test_same_id_redirect_is_valid_but_different_id_or_query_id_is_not(self):
        canonical = "https://www.bilweb.se/stockholms-lan/volvo-v60-t6-2025-kombi-506188"
        with patch.object(scraper.requests, "get", return_value=response(url=canonical, html=CAR_HTML)):
            self.assertEqual(scraper.hamta_pris_mil_fran_detaljsida(REMOVED)["pris"], 479900)
        for url in (ACTIVE+"?old=-506188", canonical.replace("-506188", "-1506188")):
            with self.subTest(url=url), patch.object(scraper.requests, "get", return_value=response(url=url, html=CAR_HTML)):
                with self.assertRaises(SourceFetchError):
                    scraper.hamta_pris_mil_fran_detaljsida(REMOVED)

    def test_removed_ad_does_not_cancel_other_detail_workers_or_enter_cache(self):
        cache = {}
        def get(url, **kwargs):
            return response() if url == REMOVED else response(url=ACTIVE, html=CAR_HTML, redirect_status=None)
        with patch.object(scraper.requests, "get", side_effect=get):
            rows, fetched, cached = scraper.hamta_detaljsidor_parallellt([{"url": REMOVED}, {"url": ACTIVE}], cache)
        self.assertEqual(set(rows), {ACTIVE})
        self.assertEqual(rows[ACTIVE]["pris"], 479900)
        self.assertEqual((fetched, cached), (2, 0))
        self.assertNotIn(REMOVED, cache)
