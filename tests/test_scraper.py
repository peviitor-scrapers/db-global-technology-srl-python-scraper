"""Unit tests for the DB Global Technology scraper (stdlib unittest only)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scraper  # noqa: E402


class UrlTests(unittest.TestCase):
    def test_build_job_url(self):
        self.assertEqual(
            scraper.build_job_url("/job/Bucharest-6A-Dimitrie-Pompeiu-Blvd/AI-Engineer_R0459186"),
            "https://db.wd3.myworkdayjobs.com/DBWebsite/job/"
            "Bucharest-6A-Dimitrie-Pompeiu-Blvd/AI-Engineer_R0459186",
        )

    def test_reject_bad_paths_and_tracking(self):
        self.assertIsNone(scraper.build_job_url(""))
        self.assertIsNone(scraper.build_job_url("/search"))  # generic page, not a job
        self.assertIsNone(scraper.build_job_url("https://evil.example/job/1"))
        self.assertIsNone(
            scraper.build_job_url("/job/Bucharest/Dev_R1?utm_source=peviitor")
        )

    def test_clean_title(self):
        self.assertEqual(scraper.clean_title("  Senior&nbsp; Java   Developer "), "Senior Java Developer")
        self.assertEqual(scraper.clean_title("N/A"), "")
        self.assertEqual(scraper.clean_title("-"), "")
        self.assertEqual(scraper.clean_title("a"), "")


class MappingTests(unittest.TestCase):
    def test_build_peviitor_job(self):
        job = scraper.build_peviitor_job(
            {
                "title": "AI Engineer (f/m/x)",
                "url": "https://db.wd3.myworkdayjobs.com/DBWebsite/job/Bucharest/AIEngineer_R1",
                "location": "Bucharest, 6A Dimitrie Pompeiu Blvd",
            },
            "2026-11-25T10:00:00Z",
        )
        self.assertEqual(job["company"], "DB GLOBAL TECHNOLOGY SRL")
        self.assertEqual(job["cif"], "32193007")
        self.assertEqual(job["location"], ["București"])
        self.assertEqual(job["status"], "scraped")
        self.assertEqual(job["date"], "2026-11-25T10:00:00Z")

    def test_no_location_when_not_bucharest(self):
        job = scraper.build_peviitor_job(
            {"title": "Developer", "url": "https://db.wd3.myworkdayjobs.com/DBWebsite/job/X/Dev_R1", "location": "Pune"},
            "2026-11-25T10:00:00Z",
        )
        self.assertNotIn("location", job)

    def test_build_jobs_deduplicates(self):
        raw = {
            "title": "Developer",
            "url": "https://db.wd3.myworkdayjobs.com/DBWebsite/job/Bucharest/Dev_R1",
            "location": "Bucharest",
        }
        jobs = scraper.build_jobs([raw, dict(raw)])
        self.assertEqual(len(jobs), 1)


class FetchTests(unittest.TestCase):
    def test_fetch_jobs_paginates_and_filters(self):
        page1 = {
            "total": 3,
            "jobPostings": [
                {
                    "title": "AI Engineer",
                    "externalPath": "/job/Bucharest/AI_R1",
                    "locationsText": "Bucharest, 6A Dimitrie Pompeiu Blvd",
                    "bulletFields": ["R1"],
                },
                {
                    "title": "QA Engineer",
                    "externalPath": "/job/Pune/QA_R2",
                    "locationsText": "Pune - Business Bay",
                    "bulletFields": ["R2"],
                },
            ],
        }
        page2 = {
            "total": 0,
            "jobPostings": [
                {
                    "title": "Java Developer",
                    "externalPath": "/job/Bucharest/Java_R3",
                    "locationsText": "Bucharest Ion Mihalache Blvd",
                    "bulletFields": ["R3"],
                }
            ],
        }
        pages = iter([page1, page2])

        def fake_http_json(method, url, body=None, **kwargs):
            self.assertEqual(method, "POST")
            self.assertEqual(body["appliedFacets"]["Country"], [scraper.ROMANIA_FACET_ID])
            return next(pages)

        with mock.patch.object(scraper, "http_json", side_effect=fake_http_json), mock.patch.object(
            scraper.time, "sleep"
        ):
            jobs = scraper.fetch_jobs(page_size=2, page_delay=0)

        self.assertEqual([job["title"] for job in jobs], ["AI Engineer", "Java Developer"])
        self.assertTrue(all(job["url"].startswith("https://db.wd3.myworkdayjobs.com/DBWebsite/job/") for job in jobs))


if __name__ == "__main__":
    unittest.main()


class RetryTests(unittest.TestCase):
    """Workday answered the scheduled run with 429s and the old 1/2/4s
    backoff gave up after ~7s (run 49166189473). 429 must now honour
    Retry-After, otherwise wait 30/60/120s; 5xx keeps the short backoff."""

    @staticmethod
    def _http_error(code, retry_after=None):
        import email.message
        import urllib.error

        headers = email.message.Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        return urllib.error.HTTPError("https://x", code, "err", headers, None)

    @staticmethod
    def _ok_response(payload):
        import io
        import json as _json

        response = mock.MagicMock()
        response.__enter__.return_value = io.BytesIO(_json.dumps(payload).encode("utf-8"))
        response.__exit__.return_value = False
        return response

    def test_429_without_retry_after_waits_30_60_120_then_succeeds(self):
        sleeps = []
        side_effects = [self._http_error(429)] * 3 + [self._ok_response({"ok": True})]
        with mock.patch.object(scraper.urllib.request, "urlopen", side_effect=side_effects):
            result = scraper.http_json("POST", "https://x", {"a": 1}, sleep=sleeps.append)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(sleeps, [30, 60, 120])

    def test_429_honours_retry_after_seconds(self):
        sleeps = []
        side_effects = [self._http_error(429, "7"), self._ok_response({"ok": 1})]
        with mock.patch.object(scraper.urllib.request, "urlopen", side_effect=side_effects):
            scraper.http_json("GET", "https://x", sleep=sleeps.append)
        self.assertEqual(sleeps, [7])

    def test_retry_after_is_capped(self):
        self.assertEqual(scraper.retry_after_seconds("99999"), scraper.MAX_RETRY_AFTER)

    def test_retry_after_http_date(self):
        from datetime import datetime, timezone

        now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(scraper.retry_after_seconds("Mon, 14 Dec 2026 12:00:45 GMT", now=now), 45)
        self.assertIsNone(scraper.retry_after_seconds("not a date"))
        self.assertIsNone(scraper.retry_after_seconds(None))

    def test_gives_up_after_attempts_without_sleeping_after_the_last(self):
        sleeps = []
        with mock.patch.object(scraper.urllib.request, "urlopen", side_effect=[self._http_error(429)] * 4):
            with self.assertRaises(scraper.urllib.error.HTTPError):
                scraper.http_json("GET", "https://x", sleep=sleeps.append)
        self.assertEqual(sleeps, [30, 60, 120])

    def test_5xx_keeps_short_exponential_backoff(self):
        sleeps = []
        side_effects = [self._http_error(503), self._http_error(502), self._ok_response({})]
        with mock.patch.object(scraper.urllib.request, "urlopen", side_effect=side_effects):
            scraper.http_json("GET", "https://x", sleep=sleeps.append)
        self.assertEqual(sleeps, [1, 2])

    def test_4xx_client_errors_are_not_retried(self):
        sleeps = []
        with mock.patch.object(scraper.urllib.request, "urlopen", side_effect=[self._http_error(404)]):
            with self.assertRaises(scraper.urllib.error.HTTPError):
                scraper.http_json("GET", "https://x", sleep=sleeps.append)
        self.assertEqual(sleeps, [])

    def test_default_page_delay_is_about_two_seconds(self):
        self.assertGreaterEqual(scraper.PAGE_DELAY, 2.0)
