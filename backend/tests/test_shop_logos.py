"""Tests for shop_logos.py: finding each shop's own logo from its page.

Everything uses synthetic HTML and fake downloads: no network is touched.
"""

import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.support import BASE, TempProject
import config
import shop_logos


def shop(slug):
    return f"{BASE}/shops/{slug}"


PAGE_WITH_OG = """<html><head>
<meta property="og:image" content="https://img.example.com/o2-logo.png">
</head><body><h1>O2</h1></body></html>"""


class ExtractionTests(unittest.TestCase):
    def test_open_graph_image_is_found(self):
        found = shop_logos.extract_image_candidates(PAGE_WITH_OG, shop("o2"))
        self.assertEqual(found, ["https://img.example.com/o2-logo.png"])

    def test_json_ld_logo_comes_first_and_relative_urls_are_resolved(self):
        html = """<script type="application/ld+json">
        {"@type":"Store","logo":"/media/ee-logo.svg","image":"https://img.example.com/ee-front.jpg"}
        </script><meta property="og:image" content="https://img.example.com/ee-share.jpg">"""
        found = shop_logos.extract_image_candidates(html, shop("ee"))
        self.assertEqual(found[0], "https://preprod.livli.com/media/ee-logo.svg")
        self.assertIn("https://img.example.com/ee-share.jpg", found)
        self.assertIn("https://img.example.com/ee-front.jpg", found)

    def test_img_tag_that_says_logo_or_names_the_shop_is_used(self):
        html = """<img src="https://img.example.com/header.png" alt="Menu">
                  <img src="https://img.example.com/sainsburys-logo.png" alt="Sainsburys logo">
                  <img src="https://img.example.com/sainsburys-store.jpg" alt="Sainsburys store">"""
        found = shop_logos.extract_image_candidates(html, shop("sainsburys"))
        self.assertEqual(found[0], "https://img.example.com/sainsburys-logo.png")
        self.assertIn("https://img.example.com/sainsburys-store.jpg", found)
        self.assertNotIn("https://img.example.com/header.png", found)   # unrelated picture

    def test_unusable_links_are_rejected(self):
        bad = [
            "http://img.example.com/plain-http.png",      # not https
            "javascript:alert(1)", "data:image/png;base64,AAAA", "blob:xyz",
            "https://img.example.com/favicon.ico",
            "https://img.example.com/sprite.png",
            "https://img.example.com/facebook.png",
            "https://preprod.livli.com/livat.svg",         # the Livat site logo
            'https://img.example.com/a"onload="x.png',
            "https://img.example.com/" + "a" * 700 + ".png",
            "",
        ]
        for value in bad:
            self.assertIsNone(shop_logos.clean_image_url(value, shop("x")), value)

    def test_next_image_wrapper_is_unwrapped(self):
        wrapped = "/_next/image?url=https%3A%2F%2Fimg.example.com%2Fa.png&w=640&q=75"
        self.assertEqual(
            shop_logos.clean_image_url(wrapped, shop("x")), "https://img.example.com/a.png"
        )

    def test_broken_json_and_empty_html_do_not_crash(self):
        html = '<script type="application/ld+json">{not json</script>'
        self.assertEqual(shop_logos.extract_image_candidates(html, shop("x")), [])
        self.assertEqual(shop_logos.extract_image_candidates("", shop("x")), [])
        self.assertEqual(shop_logos.extract_image_candidates(None, shop("x")), [])

    def test_candidate_list_is_capped(self):
        images = "".join(f'<meta property="og:image" content="https://i.example.com/{n}.png">' for n in range(40))
        self.assertLessEqual(len(shop_logos.extract_image_candidates(images, shop("x"))), 12)


class BuildMapTests(unittest.TestCase):
    def pages(self, mapping):
        calls = []

        def fetch(url):
            calls.append(url)
            return mapping.get(url)

        return fetch, calls

    @staticmethod
    def og(image):
        return f'<meta property="og:image" content="{image}">'

    def test_each_shop_gets_its_own_picture(self):
        fetch, _ = self.pages({
            shop("o2"): self.og("https://i.example.com/o2.png"),
            shop("ee"): self.og("https://i.example.com/ee.png"),
            shop("three"): self.og("https://i.example.com/three.png"),
        })
        result = shop_logos.build_logo_map([shop("o2"), shop("ee"), shop("three")], fetch=fetch)
        self.assertEqual(len(set(result.values())), 3)           # no duplicates

    def test_site_wide_picture_shared_by_different_shops_is_dropped(self):
        shared = self.og("https://i.example.com/default-share.jpg")
        fetch, _ = self.pages({
            shop("o2"): shared + self.og("https://i.example.com/o2.png"),
            shop("ee"): shared,
            shop("three"): shared,
        })
        result = shop_logos.build_logo_map([shop("o2"), shop("ee"), shop("three")], fetch=fetch)
        self.assertEqual(result, {shop_logos.page_key(shop("o2")): "https://i.example.com/o2.png"})

    def test_numbered_duplicate_borrows_the_base_shop_picture(self):
        fetch, _ = self.pages({
            shop("lidl"): self.og("https://i.example.com/lidl.png"),
            shop("lidl-1"): "<html>Test page, no picture</html>",
        })
        result = shop_logos.build_logo_map([shop("lidl"), shop("lidl-1")], fetch=fetch)
        self.assertEqual(result[shop_logos.page_key(shop("lidl-1"))], "https://i.example.com/lidl.png")
        self.assertEqual(result[shop_logos.page_key(shop("lidl"))], "https://i.example.com/lidl.png")

    def test_lidl_and_lidl1_sharing_one_picture_is_not_treated_as_site_wide(self):
        same = self.og("https://i.example.com/lidl.png")
        fetch, _ = self.pages({shop("lidl"): same, shop("lidl-1"): same})
        result = shop_logos.build_logo_map([shop("lidl"), shop("lidl-1")], fetch=fetch)
        self.assertEqual(len(result), 2)

    def test_lidl1_and_sainsburys_use_their_curated_store_photos(self):
        lidl_url = shop("lidl-1")
        sainsburys_url = shop("sainsburys")
        fetch, _ = self.pages(
            {
                lidl_url: self.og("https://images.example.com/animalix.jpg"),
                sainsburys_url: "<html>No photo found</html>",
            }
        )

        result = shop_logos.build_photo_map([lidl_url, sainsburys_url], fetch=fetch)

        self.assertEqual(
            result[shop_logos.page_key(lidl_url)],
            shop_logos.PHOTO_OVERRIDES[shop_logos.page_key(lidl_url)],
        )
        self.assertEqual(
            result[shop_logos.page_key(sainsburys_url)],
            shop_logos.PHOTO_OVERRIDES[shop_logos.page_key(sainsburys_url)],
        )

    def test_pages_outside_the_site_or_not_shops_are_never_downloaded(self):
        fetch, calls = self.pages({})
        shop_logos.build_logo_map(
            [
                "https://evil.example.com/hammersmith/en/shops/x",
                "http://169.254.169.254/latest/meta-data/shops/",
                f"{BASE}/contact-us",
                f"{BASE}/news/story",
            ],
            fetch=fetch,
        )
        self.assertEqual(calls, [])

    def test_one_failing_page_does_not_stop_the_others(self):
        def fetch(url):
            if url.endswith("/boom"):
                raise RuntimeError("download exploded")
            return self.og("https://i.example.com/ok.png")

        result = shop_logos.build_logo_map([shop("boom"), shop("ok")], fetch=fetch)
        self.assertIn(shop_logos.page_key(shop("ok")), result)
        self.assertNotIn(shop_logos.page_key(shop("boom")), result)

    def test_verify_moves_on_to_the_next_candidate(self):
        html = self.og("https://i.example.com/broken.png") + self.og("https://i.example.com/good.png")
        fetch, _ = self.pages({shop("o2"): html})
        result = shop_logos.build_logo_map(
            [shop("o2")], fetch=fetch, verify=lambda image: image.endswith("good.png")
        )
        self.assertEqual(result[shop_logos.page_key(shop("o2"))], "https://i.example.com/good.png")

    def test_verify_failing_everywhere_leaves_no_entry(self):
        fetch, _ = self.pages({shop("o2"): PAGE_WITH_OG})
        result = shop_logos.build_logo_map([shop("o2")], fetch=fetch, verify=lambda image: False)
        self.assertEqual(result, {})


class SafetyTests(unittest.TestCase):
    def test_host_allow_list(self):
        self.assertTrue(shop_logos.is_allowed_page(shop("o2")))
        self.assertFalse(shop_logos.is_allowed_page("https://preprod.livli.com.evil.example/shops/x"))
        self.assertFalse(shop_logos.is_allowed_page("ftp://preprod.livli.com/shops/x"))
        self.assertFalse(shop_logos.is_allowed_page("file:///etc/passwd"))
        self.assertFalse(shop_logos.is_allowed_page(""))

    def test_private_and_local_addresses_are_refused(self):
        for host in ("127.0.0.1", "10.1.2.3", "192.168.0.5", "169.254.169.254", "::1", "0.0.0.0"):
            self.assertFalse(shop_logos._is_public_host(host), host)

    def test_check_image_refuses_non_https_and_local_targets_without_any_request(self):
        with mock.patch("shop_logos.requests.get") as get:
            self.assertFalse(shop_logos.check_image("http://i.example.com/a.png"))
            self.assertFalse(shop_logos.check_image("https://127.0.0.1/a.png"))
            self.assertFalse(shop_logos.check_image("https://localhost/a.png"))
            get.assert_not_called()

    def _response(self, status=200, kind="image/png", headers=None):
        response = mock.MagicMock()
        response.status_code = status
        response.headers = {"Content-Type": kind, **(headers or {})}
        return response

    def test_check_image_accepts_only_real_images(self):
        with mock.patch("shop_logos._is_public_host", return_value=True), \
                mock.patch("shop_logos.requests.get") as get:
            get.return_value = self._response()
            self.assertTrue(shop_logos.check_image("https://i.example.com/a.png"))
            get.return_value = self._response(kind="text/html")
            self.assertFalse(shop_logos.check_image("https://i.example.com/a.png"))
            get.return_value = self._response(status=404)
            self.assertFalse(shop_logos.check_image("https://i.example.com/a.png"))
            get.return_value = self._response(headers={"Content-Length": "99999999"})
            self.assertFalse(shop_logos.check_image("https://i.example.com/a.png"))

    def test_check_image_redirect_to_a_local_address_is_refused(self):
        def fake_get(url, **kwargs):
            if "127.0.0.1" in url:
                raise AssertionError("must never be requested")
            return self._response(status=302, headers={"Location": "https://127.0.0.1/secret.png"})

        with mock.patch("shop_logos._is_public_host", side_effect=lambda h: h != "127.0.0.1"), \
                mock.patch("shop_logos.requests.get", side_effect=fake_get):
            self.assertFalse(shop_logos.check_image("https://i.example.com/a.png"))

    def test_fetch_html_refuses_foreign_hosts_and_reads_a_bounded_amount(self):
        with mock.patch("shop_logos.requests.get") as get:
            self.assertIsNone(shop_logos.fetch_html("https://evil.example.com/shops/x"))
            get.assert_not_called()

        response = mock.MagicMock(status_code=200, url=shop("x"), encoding="utf-8")
        response.headers = {"Content-Type": "text/html"}
        response.iter_content.return_value = iter([b"a" * 1_000_000] * 50)   # 50 MB offered
        with mock.patch("shop_logos.requests.get", return_value=response):
            body = shop_logos.fetch_html(shop("x"))
        self.assertLessEqual(len(body), shop_logos.MAX_PAGE_BYTES + 1_000_000)

    def test_fetch_html_ignores_a_redirect_that_leaves_the_site(self):
        response = mock.MagicMock(status_code=200, url="https://evil.example.com/x", encoding="utf-8")
        response.headers = {"Content-Type": "text/html"}
        response.iter_content.return_value = iter([b"<html></html>"])
        with mock.patch("shop_logos.requests.get", return_value=response):
            self.assertIsNone(shop_logos.fetch_html(shop("x")))


class FileTests(unittest.TestCase):
    def setUp(self):
        self.p = TempProject()
        self.addCleanup(self.p.cleanup)

    def test_round_trip(self):
        mapping = {shop_logos.page_key(shop("o2")): "https://i.example.com/o2.png"}
        shop_logos.save_logo_map(mapping)
        self.assertEqual(shop_logos.read_logo_file(), mapping)
        self.assertEqual(list(config.LOGO_FILE.parent.glob("*.tmp")), [])      # no leftovers

    def test_missing_or_damaged_file_gives_an_empty_map(self):
        self.assertEqual(shop_logos.read_logo_file(), {})
        config.LOGO_FILE.write_text("{not json", encoding="utf-8")
        self.assertEqual(shop_logos.read_logo_file(), {})
        config.LOGO_FILE.write_text('{"logos": ["a"]}', encoding="utf-8")
        self.assertEqual(shop_logos.read_logo_file(), {})

    def test_hostile_entries_in_the_file_are_filtered_out(self):
        config.LOGO_FILE.write_text(json.dumps({"logos": {
            "a": "https://i.example.com/ok.png",
            "b": "javascript:alert(1)",
            "c": "http://i.example.com/plain.png",
            "d": 'https://i.example.com/x.png"onerror="alert(1)',
            "e": 5,
        }}), encoding="utf-8")
        self.assertEqual(shop_logos.read_logo_file(), {"a": "https://i.example.com/ok.png"})

    def test_staleness(self):
        self.assertTrue(shop_logos.file_is_stale())
        shop_logos.save_logo_map({"a": "https://i.example.com/a.png"})
        self.assertFalse(shop_logos.file_is_stale())
        self.assertTrue(shop_logos.file_is_stale(now=time.time() + 8 * 24 * 3600))


class BackgroundRefreshTests(unittest.TestCase):
    def setUp(self):
        self.p = TempProject()
        self.addCleanup(self.p.cleanup)
        shop_logos._state.update(running=False, last_attempt=0.0)
        self.addCleanup(shop_logos._state.update, running=False, last_attempt=0.0)

    def test_switched_off_with_environment_variable(self):
        with mock.patch.dict(os.environ, {"LIVAT_LOGOS": "0"}), \
                mock.patch("shop_logos.threading.Thread") as thread:
            self.assertFalse(shop_logos.refresh_in_background([shop("o2")]))
            thread.assert_not_called()

    def test_fresh_file_is_not_rebuilt(self):
        shop_logos.save_logo_map(
            {"a": "https://i.example.com/a.png"},
            photos={"a": "https://i.example.com/a-photo.jpg"},
        )
        with mock.patch("shop_logos.threading.Thread") as thread:
            self.assertFalse(shop_logos.refresh_in_background([shop("o2")]))
            thread.assert_not_called()

    def test_missing_file_starts_one_build_and_not_two(self):
        with mock.patch("shop_logos.threading.Thread") as thread:
            self.assertTrue(shop_logos.refresh_in_background([shop("o2")]))
            self.assertFalse(shop_logos.refresh_in_background([shop("o2")]))   # already running
            self.assertEqual(thread.call_count, 1)

    def test_a_failed_build_never_overwrites_a_good_file(self):
        shop_logos.save_logo_map({"keep": "https://i.example.com/keep.png"})
        os.utime(config.LOGO_FILE, (1, 1))                                      # make it stale
        with mock.patch("shop_logos.build_logo_map", return_value={}):
            started = shop_logos.refresh_in_background([shop("o2")], force=True)
            self.assertTrue(started)
            for _ in range(100):
                if not shop_logos._state["running"]:
                    break
                time.sleep(0.05)
        self.assertEqual(shop_logos.read_logo_file(), {"keep": "https://i.example.com/keep.png"})


if __name__ == "__main__":
    unittest.main()
