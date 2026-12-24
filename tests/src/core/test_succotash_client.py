"""Unit tests for SuccotashClient using httpx.MockTransport."""

import json
import unittest

import httpx

from src.core.succotash_client import (
    SuccotashAuthError,
    SuccotashClient,
    SuccotashError,
    SuccotashNotFoundError,
    SuccotashRateLimitError,
    SuccotashTimeoutError,
    SuccotashValidationError,
)


def _sample_question(qid: str = "q-1", tier: int = 2) -> dict:
    return {
        "id": qid,
        "article_title": "Star Wars (film)",
        "question_text": "Which studio distributed Star Wars in 1977?",
        "answer": "20th Century Fox",
        "alternate_answers": ["Twentieth Century-Fox", "Fox"],
        "category": "FILM HISTORY",
        "verbatim_quote": "20th Century Fox agreed to finance the film.",
        "section_title": "Production > Development",
        "section_url": "https://en.wikipedia.org/wiki/Star_Wars_(film)#Development",
        "blind_solved": True,
        "interestingness": 4,
        "difficulty_tier": tier,
        "difficulty_score": 0.36,
        "times_served": 1,
        "similarity": None,
    }


class TestSuccotashClient(unittest.TestCase):
    def _make_client(self, handler, *, sleep=None, monotonic=None) -> SuccotashClient:
        transport = httpx.MockTransport(handler)
        client = SuccotashClient(
            api_key="test-secret-key",
            base_url="https://succotash.example.test/",
            transport=transport,
            sleep=sleep or (lambda _: None),
            monotonic=monotonic or (lambda: 0.0),
        )
        self.addCleanup(client.close)
        return client

    def test_init_validates_key_and_url_and_strips_slash(self):
        with self.assertRaises(ValueError):
            SuccotashClient(api_key="")
        with self.assertRaises(ValueError):
            SuccotashClient(api_key="   ")
        with self.assertRaises(ValueError):
            SuccotashClient(api_key="key", base_url="   ")

        transport = httpx.MockTransport(lambda req: httpx.Response(200, json={}))
        with SuccotashClient(
            api_key=" k ", base_url="https://example.com/", transport=transport
        ) as client:
            self.assertEqual(client.base_url, "https://example.com")

    def test_injected_httpx_client_not_closed_by_wrapper(self):
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"status": "ok"})
        )
        raw_client = httpx.Client(base_url="https://example.com", transport=transport)
        self.addCleanup(raw_client.close)

        client = SuccotashClient(
            api_key="key", base_url="https://example.com", client=raw_client
        )
        self.assertEqual(client.healthz(), {"status": "ok"})
        client.close()
        self.assertFalse(raw_client.is_closed)

    def test_healthz_is_unauthenticated(self):
        seen_headers = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen_headers.update(dict(request.headers))
            self.assertEqual(request.url.path, "/healthz")
            return httpx.Response(
                200, json={"status": "ok", "database": "ok", "env": "prod"}
            )

        client = self._make_client(handler)
        result = client.healthz()

        self.assertEqual(result["status"], "ok")
        self.assertNotIn("x-api-key", seen_headers)

    def test_get_stats_and_get_question_send_api_key(self):
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers.get("x-api-key"), "test-secret-key")
            if request.url.path == "/v1/stats":
                return httpx.Response(200, json={"total_questions": 264})
            if request.url.path == "/v1/questions/q-1":
                return httpx.Response(200, json=_sample_question("q-1"))
            return httpx.Response(404)

        client = self._make_client(handler)
        self.assertEqual(client.get_stats(), {"total_questions": 264})
        detail = client.get_question("q-1")
        self.assertEqual(detail["id"], "q-1")

    def test_browse_questions_forwards_filters(self):
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["params"] = dict(request.url.params)
            return httpx.Response(
                200, json={"count": 1, "questions": [_sample_question("q-9", tier=1)]}
            )

        client = self._make_client(handler)
        questions = client.browse_questions(
            search="fox",
            article="Star Wars (film)",
            category="FILM HISTORY",
            difficulty="easy",
            limit=5,
        )

        self.assertEqual(len(questions), 1)
        self.assertEqual(questions[0].id, "q-9")
        self.assertEqual(questions[0].difficulty_tier, 1)
        self.assertEqual(
            captured["params"],
            {
                "limit": "5",
                "search": "fox",
                "article": "Star Wars (film)",
                "category": "FILM HISTORY",
                "difficulty": "easy",
            },
        )

    def test_draw_questions_ready_200(self):
        captured_body = {}

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.path, "/v1/questions/draw")
            captured_body.update(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "status": "ready",
                    "source": "topic",
                    "target": "star wars",
                    "cache_hit": True,
                    "pool_remaining": 11,
                    "topup_job_id": None,
                    "difficulty_notice": None,
                    "questions": [_sample_question("uuid-1", tier=2)],
                },
            )

        client = self._make_client(handler)
        res = client.draw_questions(
            topic="star wars",
            count=1,
            difficulty="easy",
            exclude_ids=["old-1"],
            on_shortfall="enqueue",
            proactive_topup=True,
        )

        self.assertEqual(res.status, "ready")
        self.assertTrue(res.cache_hit)
        self.assertEqual(res.pool_remaining, 11)
        self.assertEqual(len(res.questions), 1)
        self.assertEqual(res.questions[0].answer, "20th Century Fox")
        self.assertEqual(
            res.questions[0].alternate_answers, ["Twentieth Century-Fox", "Fox"]
        )
        self.assertEqual(captured_body["topic"], "star wars")
        self.assertEqual(captured_body["difficulty"], "easy")
        self.assertEqual(captured_body["exclude_ids"], ["old-1"])

    def test_draw_questions_generating_202_and_wait_for_job(self):
        polls = [
            {"job_id": "job-1", "status": "queued", "step_label": "Queued"},
            {"job_id": "job-1", "status": "running", "step_label": "Verifying"},
            {
                "job_id": "job-1",
                "status": "succeeded",
                "questions": [_sample_question("uuid-2", tier=1)],
                "input_tokens": 1200,
                "output_tokens": 300,
                "cached_tokens": 400,
            },
        ]
        slept = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/questions/draw":
                return httpx.Response(
                    202,
                    json={
                        "status": "generating",
                        "job_id": "job-1",
                        "poll_url": "/v1/jobs/job-1",
                        "step_label": "Queued",
                        "step_index": 0,
                        "total_steps": 7,
                        "partial_questions": [],
                    },
                )
            if request.url.path == "/v1/jobs/job-1":
                return httpx.Response(200, json=polls.pop(0))
            return httpx.Response(404)

        now = [0.0]

        def fake_monotonic():
            return now[0]

        def fake_sleep(dt):
            slept.append(dt)
            now[0] += dt

        client = self._make_client(handler, sleep=fake_sleep, monotonic=fake_monotonic)
        draw = client.draw_questions(difficulty="easy")
        self.assertEqual(draw.status, "generating")
        self.assertEqual(draw.job_id, "job-1")

        job = client.wait_for_job("job-1", poll_interval=1.5, timeout=30.0)
        self.assertEqual(job.status, "succeeded")
        self.assertEqual(len(job.questions), 1)
        self.assertEqual(job.questions[0].id, "uuid-2")
        self.assertEqual(job.input_tokens, 1200)
        self.assertEqual(slept, [1.5, 1.5])

    def test_wait_for_job_times_out(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"job_id": "job-slow", "status": "running", "step_label": "Gen"},
            )

        now = [0.0]

        def fake_sleep(dt):
            now[0] += dt

        client = self._make_client(handler, sleep=fake_sleep, monotonic=lambda: now[0])
        with self.assertRaises(SuccotashTimeoutError):
            client.wait_for_job("job-slow", poll_interval=2.0, timeout=5.0)

    def test_create_job_and_selector_validation(self):
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["body"] = json.loads(request.content)
            return httpx.Response(
                202,
                json={"id": "job-99", "status": "queued", "coalesced": True},
            )

        client = self._make_client(handler)
        job = client.create_job(topic="90s NBA rivalries", count=5, difficulty="easy")
        self.assertEqual(job.job_id, "job-99")
        self.assertTrue(job.coalesced)
        self.assertEqual(captured["body"]["topic"], "90s NBA rivalries")

        with self.assertRaises(ValueError):
            client.create_job()
        with self.assertRaises(ValueError):
            client.create_job(topic="a", article="b")
        with self.assertRaises(ValueError):
            client.draw_questions(topic="a", featured_date="2026-12-25")

    def test_non_retryable_error_statuses(self):
        for status, exc_cls in (
            (401, SuccotashAuthError),
            (404, SuccotashNotFoundError),
            (422, SuccotashValidationError),
            (400, SuccotashError),
        ):
            with self.subTest(status=status):
                calls = [0]

                def handler(request: httpx.Request, code=status) -> httpx.Response:
                    calls[0] += 1
                    return httpx.Response(code, text="boom")

                client = self._make_client(handler)
                with self.assertRaises(exc_cls):
                    client.get_stats()
                self.assertEqual(calls[0], 1)

    def test_retries_transient_503_and_transport_error_then_succeeds(self):
        attempts = [0]
        slept = []

        def handler(request: httpx.Request) -> httpx.Response:
            attempts[0] += 1
            if attempts[0] == 1:
                raise httpx.ConnectError("cold start")
            if attempts[0] == 2:
                return httpx.Response(503, text="waking up")
            return httpx.Response(200, json={"status": "ok"})

        client = self._make_client(handler, sleep=slept.append)
        self.assertEqual(client.healthz(), {"status": "ok"})
        self.assertEqual(attempts[0], 3)
        self.assertEqual(len(slept), 2)

    def test_exhausted_transport_errors_raise_succotash_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out")

        client = self._make_client(handler)
        with self.assertRaises(SuccotashError):
            client.get_stats()

    def test_rate_limit_429_respects_short_retry_after_and_fails_on_budget_cap(self):
        # Short Retry-After retries and succeeds
        attempts = [0]
        slept = []

        def handler_retry(request: httpx.Request) -> httpx.Response:
            attempts[0] += 1
            if attempts[0] == 1:
                return httpx.Response(429, headers={"Retry-After": "1"}, text="slow")
            return httpx.Response(200, json={"ok": True})

        client = self._make_client(handler_retry, sleep=slept.append)
        self.assertEqual(client.get_stats(), {"ok": True})
        self.assertEqual(slept, [1.0])

        # Long or missing Retry-After raises immediately without sleeping
        for headers in ({}, {"Retry-After": "60"}, {"Retry-After": "not-a-num"}):
            with self.subTest(headers=headers):
                slept_long = []
                client_cap = self._make_client(
                    lambda req, h=headers: httpx.Response(429, headers=h, text="cap"),
                    sleep=slept_long.append,
                )
                with self.assertRaises(SuccotashRateLimitError):
                    client_cap.get_stats()
                self.assertEqual(slept_long, [])

    def test_invalid_json_raises_succotash_error(self):
        client = self._make_client(
            lambda req: httpx.Response(200, content=b"not json at all")
        )
        with self.assertRaises(SuccotashError):
            client.healthz()


if __name__ == "__main__":
    unittest.main()
