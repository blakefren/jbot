"""HTTP client for the Succotash on-demand trivia service."""

from dataclasses import dataclass, field
import logging
import time
from typing import Any, Callable

import httpx

DEFAULT_SUCCOTASH_URL = "https://succotash-production.up.railway.app"
DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_POLL_INTERVAL_SECONDS = 2.0
DEFAULT_POLL_TIMEOUT_SECONDS = 180.0
_TRANSIENT_STATUS_CODES = frozenset({500, 502, 503, 504})
_RETRY_DELAYS = (1.5, 3.0)
_MAX_RETRY_AFTER_SECONDS = 5.0


class SuccotashError(Exception):
    """Base error raised for Succotash API failures."""


class SuccotashAuthError(SuccotashError):
    """Raised on 401 Unauthorized responses."""


class SuccotashNotFoundError(SuccotashError):
    """Raised on 404 Not Found responses."""


class SuccotashValidationError(SuccotashError):
    """Raised on 422 Unprocessable Entity responses."""


class SuccotashRateLimitError(SuccotashError):
    """Raised on 429 Too Many Requests or daily budget cap responses."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class SuccotashTimeoutError(SuccotashError):
    """Raised when polling an asynchronous generation job times out."""


@dataclass(frozen=True)
class SuccotashQuestion:
    """Single trivia question returned by Succotash."""

    id: str
    article_title: str
    question_text: str
    answer: str
    alternate_answers: list[str] = field(default_factory=list)
    category: str = ""
    verbatim_quote: str | None = None
    section_title: str | None = None
    section_url: str | None = None
    blind_solved: bool | None = None
    interestingness: int | None = None
    difficulty_tier: int | None = None
    difficulty_score: float | None = None
    times_served: int | None = None
    similarity: float | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SuccotashQuestion":
        raw_alts = data.get("alternate_answers") or []
        alternates = [str(a).strip() for a in raw_alts if str(a).strip()]
        return cls(
            id=str(data.get("id") or ""),
            article_title=str(data.get("article_title") or ""),
            question_text=str(data.get("question_text") or ""),
            answer=str(data.get("answer") or ""),
            alternate_answers=alternates,
            category=str(data.get("category") or ""),
            verbatim_quote=data.get("verbatim_quote"),
            section_title=data.get("section_title"),
            section_url=data.get("section_url"),
            blind_solved=data.get("blind_solved"),
            interestingness=data.get("interestingness"),
            difficulty_tier=data.get("difficulty_tier"),
            difficulty_score=data.get("difficulty_score"),
            times_served=data.get("times_served"),
            similarity=data.get("similarity"),
        )


@dataclass(frozen=True)
class SuccotashDrawResult:
    """Result from POST /v1/questions/draw (either 200 ready or 202 generating)."""

    status: str
    questions: list[SuccotashQuestion] = field(default_factory=list)
    source: str | None = None
    target: str | None = None
    cache_hit: bool = False
    pool_remaining: int | None = None
    topup_job_id: str | None = None
    difficulty_notice: str | None = None
    job_id: str | None = None
    poll_url: str | None = None
    step_label: str | None = None
    step_index: int | None = None
    total_steps: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SuccotashDrawResult":
        raw_questions = data.get("questions") or data.get("partial_questions") or []
        questions = [SuccotashQuestion.from_dict(q) for q in raw_questions]
        return cls(
            status=str(data.get("status") or ""),
            questions=questions,
            source=data.get("source"),
            target=data.get("target"),
            cache_hit=bool(data.get("cache_hit", False)),
            pool_remaining=data.get("pool_remaining"),
            topup_job_id=data.get("topup_job_id"),
            difficulty_notice=data.get("difficulty_notice"),
            job_id=data.get("job_id"),
            poll_url=data.get("poll_url"),
            step_label=data.get("step_label"),
            step_index=data.get("step_index"),
            total_steps=data.get("total_steps"),
        )


@dataclass(frozen=True)
class SuccotashJob:
    """Status and hydrated questions for an asynchronous generation job."""

    job_id: str
    status: str
    questions: list[SuccotashQuestion] = field(default_factory=list)
    step_index: int | None = None
    total_steps: int | None = None
    step_label: str | None = None
    difficulty_notice: str | None = None
    error_message: str | None = None
    coalesced: bool = False
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SuccotashJob":
        raw_questions = data.get("questions") or []
        questions = [SuccotashQuestion.from_dict(q) for q in raw_questions]
        job_id = str(data.get("job_id") or data.get("id") or "")
        return cls(
            job_id=job_id,
            status=str(data.get("status") or ""),
            questions=questions,
            step_index=data.get("step_index"),
            total_steps=data.get("total_steps"),
            step_label=data.get("step_label"),
            difficulty_notice=data.get("difficulty_notice"),
            error_message=data.get("error_message"),
            coalesced=bool(data.get("coalesced", False)),
            input_tokens=data.get("input_tokens"),
            output_tokens=data.get("output_tokens"),
            cached_tokens=data.get("cached_tokens"),
        )


def _validate_selectors(
    topic: str | None,
    article: str | None,
    featured_date: str | None,
    *,
    require_one: bool = False,
) -> dict[str, str]:
    selectors = {
        key: val
        for key, val in (
            ("topic", topic),
            ("article", article),
            ("featured_date", featured_date),
        )
        if val is not None
    }
    if len(selectors) > 1:
        raise ValueError(
            "Provide at most one of 'topic', 'article', or 'featured_date'."
        )
    if require_one and not selectors:
        raise ValueError(
            "Provide exactly one of 'topic', 'article', or 'featured_date'."
        )
    return selectors


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        delay = float(header_value.strip())
    except ValueError:
        return None
    return delay if delay >= 0 else None


class SuccotashClient:
    """Synchronous httpx client for Succotash.

    Callers from async Discord tasks should wrap blocking calls via
    ``asyncio.to_thread()``, matching ``GeminiManager``.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_SUCCOTASH_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        if not api_key or not api_key.strip():
            raise ValueError("Succotash API key is required.")
        if not base_url or not base_url.strip():
            raise ValueError("Succotash base URL is required.")

        self.base_url = base_url.rstrip("/")
        self._api_key = api_key.strip()
        self._sleep = sleep
        self._monotonic = monotonic
        self._owns_client = client is None
        if client is not None:
            self._client = client
        else:
            client_kwargs: dict[str, Any] = {
                "base_url": self.base_url,
                "timeout": timeout,
            }
            if transport is not None:
                client_kwargs["transport"] = transport
            self._client = httpx.Client(**client_kwargs)
        logging.info("SuccotashClient initialized for %s.", self.base_url)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "SuccotashClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {}
        if authenticated:
            headers["X-API-Key"] = self._api_key

        max_attempts = len(_RETRY_DELAYS) + 1
        last_error: Exception | None = None

        for attempt in range(max_attempts):
            try:
                response = self._client.request(
                    method,
                    path,
                    headers=headers,
                    json=json_body,
                    params=params,
                )
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < len(_RETRY_DELAYS):
                    delay = _RETRY_DELAYS[attempt]
                    logging.warning(
                        "Succotash %s %s failed (attempt %d/%d): %s. Retrying in %.1fs...",
                        method,
                        path,
                        attempt + 1,
                        max_attempts,
                        exc,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise SuccotashError(
                    f"Succotash request {method} {path} failed: {exc}"
                ) from exc

            status = response.status_code
            if status in (200, 202):
                try:
                    return response.json()
                except ValueError as exc:
                    raise SuccotashError(
                        f"Succotash returned invalid JSON for {method} {path}"
                    ) from exc

            if status == 401:
                raise SuccotashAuthError(
                    "Succotash rejected the API key (401 Unauthorized)."
                )
            if status == 404:
                raise SuccotashNotFoundError(
                    f"Succotash resource not found: {method} {path}"
                )
            if status == 422:
                raise SuccotashValidationError(
                    f"Succotash rejected request payload (422): {response.text}"
                )
            if status == 429:
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                if (
                    retry_after is not None
                    and retry_after <= _MAX_RETRY_AFTER_SECONDS
                    and attempt < len(_RETRY_DELAYS)
                ):
                    logging.warning(
                        "Succotash rate-limited %s %s (429). Retrying after %.1fs...",
                        method,
                        path,
                        retry_after,
                    )
                    self._sleep(retry_after)
                    continue
                raise SuccotashRateLimitError(
                    f"Succotash rate limit or daily budget reached (429): {response.text}",
                    retry_after=retry_after,
                )
            if status in _TRANSIENT_STATUS_CODES and attempt < len(_RETRY_DELAYS):
                delay = _RETRY_DELAYS[attempt]
                logging.warning(
                    "Succotash %s %s returned %d (attempt %d/%d). Retrying in %.1fs...",
                    method,
                    path,
                    status,
                    attempt + 1,
                    max_attempts,
                    delay,
                )
                self._sleep(delay)
                continue

            raise SuccotashError(
                f"Succotash {method} {path} failed with HTTP {status}: {response.text}"
            )

        raise SuccotashError(
            f"Succotash request {method} {path} failed after {max_attempts} attempts: {last_error}"
        )

    def healthz(self) -> dict[str, Any]:
        """Unauthenticated service healthcheck (GET /healthz)."""
        return self._request_json("GET", "/healthz", authenticated=False)

    def get_stats(self) -> dict[str, Any]:
        """Return bank counts by difficulty tier and daily UTC budget usage."""
        return self._request_json("GET", "/v1/stats")

    def draw_questions(
        self,
        *,
        topic: str | None = None,
        article: str | None = None,
        featured_date: str | None = None,
        category: str | None = None,
        count: int = 1,
        difficulty: int | str | None = None,
        exclude_ids: list[str] | None = None,
        on_shortfall: str = "enqueue",
        proactive_topup: bool = True,
    ) -> SuccotashDrawResult:
        """Draw verified questions from Succotash (POST /v1/questions/draw)."""
        payload: dict[str, Any] = _validate_selectors(
            topic, article, featured_date, require_one=False
        )
        payload["category"] = category
        payload["count"] = count
        if difficulty is not None:
            payload["difficulty"] = difficulty
        payload["exclude_ids"] = list(exclude_ids or [])
        payload["on_shortfall"] = on_shortfall
        payload["proactive_topup"] = proactive_topup

        data = self._request_json("POST", "/v1/questions/draw", json_body=payload)
        return SuccotashDrawResult.from_dict(data)

    def create_job(
        self,
        *,
        topic: str | None = None,
        article: str | None = None,
        featured_date: str | None = None,
        count: int = 5,
        difficulty: int | str | None = None,
        fresh_only: bool = False,
        force: bool = False,
        exclude_ids: list[str] | None = None,
    ) -> SuccotashJob:
        """Enqueue a background topic generation job (POST /v1/jobs)."""
        payload: dict[str, Any] = _validate_selectors(
            topic, article, featured_date, require_one=True
        )
        payload["count"] = count
        if difficulty is not None:
            payload["difficulty"] = difficulty
        payload["fresh_only"] = fresh_only
        payload["force"] = force
        payload["exclude_ids"] = list(exclude_ids or [])

        data = self._request_json("POST", "/v1/jobs", json_body=payload)
        return SuccotashJob.from_dict(data)

    def get_job(self, job_id: str) -> SuccotashJob:
        """Poll a single generation job snapshot (GET /v1/jobs/{job_id})."""
        data = self._request_json("GET", f"/v1/jobs/{job_id}")
        return SuccotashJob.from_dict(data)

    def wait_for_job(
        self,
        job_id: str,
        *,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
        timeout: float = DEFAULT_POLL_TIMEOUT_SECONDS,
    ) -> SuccotashJob:
        """Poll a generation job until it succeeds, fails, or exceeds timeout."""
        deadline = self._monotonic() + timeout
        while True:
            job = self.get_job(job_id)
            if job.status in ("succeeded", "failed"):
                return job
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise SuccotashTimeoutError(
                    f"Succotash job {job_id} timed out after {timeout:.1f}s "
                    f"(last status: {job.status}, step: {job.step_label})"
                )
            self._sleep(min(poll_interval, remaining))

    def browse_questions(
        self,
        *,
        search: str | None = None,
        article: str | None = None,
        category: str | None = None,
        difficulty: int | str | None = None,
        limit: int = 10,
    ) -> list[SuccotashQuestion]:
        """Browse or search banked verified questions (GET /v1/questions)."""
        params: dict[str, Any] = {"limit": limit}
        if search is not None:
            params["search"] = search
        if article is not None:
            params["article"] = article
        if category is not None:
            params["category"] = category
        if difficulty is not None:
            params["difficulty"] = difficulty

        data = self._request_json("GET", "/v1/questions", params=params)
        return [SuccotashQuestion.from_dict(q) for q in (data.get("questions") or [])]

    def get_question(self, question_id: str) -> dict[str, Any]:
        """Fetch full question details, citation, and difficulty_signals."""
        return self._request_json("GET", f"/v1/questions/{question_id}")
