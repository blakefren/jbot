#!/usr/bin/env python
"""Local owner CLI for calibrating Succotash before serving it in live games.

Examples:
    python scripts/test_succotash.py --stats
    python scripts/test_succotash.py --browse --difficulty easy --limit 5
    python scripts/test_succotash.py --draw --difficulty easy --count 3 --check-pipeline
    python scripts/test_succotash.py --draw --topic "December 2026 current events" --difficulty easy
    python scripts/test_succotash.py --draw --topic "Christmas traditions" --difficulty easy
"""

import argparse
from datetime import date
import json
import logging
import os
import sys
import time

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, project_root)

from data.readers.question_selector import QuestionSelector
from data.readers.question_source import (
    SuccotashQuestionSource,
    resolve_news_topic,
)
from src.cfg.main import ConfigReader
from src.core.answer_checker import AnswerChecker
from src.core.gemini_manager import DEFAULT_GEMINI_MODEL, GeminiManager
from src.core.guess_display import format_question_source
from src.core.succotash_client import (
    DEFAULT_POLL_TIMEOUT_SECONDS,
    SuccotashClient,
    SuccotashError,
    SuccotashQuestion,
)


def _parse_difficulty(raw: str | None) -> int | str | None:
    if raw is None or raw == "":
        return None
    if raw.isdigit():
        return int(raw)
    return raw


def _build_optional_gemini(config: ConfigReader) -> GeminiManager | None:
    try:
        api_key = config.get_gemini_api_key()
    except Exception:
        return None
    return GeminiManager(
        api_key=api_key,
        model=config.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL),
        fallback_model=config.get("GEMINI_FALLBACK_MODEL") or None,
    )


def _print_question(
    idx: int,
    raw_q: SuccotashQuestion,
    source: SuccotashQuestionSource,
    *,
    selector: QuestionSelector | None = None,
    checker: AnswerChecker | None = None,
    target: str | None = None,
    draw_source: str | None = None,
    period_label: str | None = None,
) -> None:
    q = source.to_question(
        raw_q, target=target, draw_source=draw_source, period_label=period_label
    )
    print("=" * 80)
    print(
        f"[{idx}] id={raw_q.id} | tier={raw_q.difficulty_tier} "
        f"(score={raw_q.difficulty_score}) | interestingness={raw_q.interestingness} "
        f"| blind_solved={raw_q.blind_solved} | times_served={raw_q.times_served}"
    )
    print(f"Category:  {q.category}")
    print(f"Value:     ${q.clue_value}")
    print(f"Question:  {q.question}")
    print(f"Answer:    {q.answer}")
    if q.alternative_answers:
        print(f"Alts:      {', '.join(q.alternative_answers)}")
    print(f"Article:   {raw_q.article_title} ({raw_q.section_title or 'top'})")
    if raw_q.section_url:
        print(f"URL:       {raw_q.section_url}")
    if raw_q.verbatim_quote:
        print(f"Quote:     {raw_q.verbatim_quote}")

    if checker is not None:
        all_answers = [q.answer, *q.alternative_answers]
        self_ok = all(checker.is_correct(ans, ans) for ans in all_answers)
        print(
            f"Checker:   {'OK' if self_ok else 'MISMATCH'} "
            f"({len(all_answers)} accepted forms)"
        )

    if selector is not None:
        t0 = time.monotonic()
        is_valid = selector.validate_question(q)
        val_ms = (time.monotonic() - t0) * 1000
        print(f"Validator: {'VALID' if is_valid else 'INVALID'} ({val_ms:.0f} ms)")

        t0 = time.monotonic()
        hint = selector.get_hint_from_gemini(q)
        hint_ms = (time.monotonic() - t0) * 1000
        print(f"Hint:      {hint or '<none>'} ({hint_ms:.0f} ms)")

    if checker is not None or selector is not None:
        print("\n--- Source Button Preview ---")
        print(format_question_source(q))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--stats", action="store_true", help="Print /healthz and /v1/stats."
    )
    parser.add_argument(
        "--browse",
        action="store_true",
        help="Read-only browse via GET /v1/questions (does not increment times_served).",
    )
    parser.add_argument(
        "--draw",
        action="store_true",
        help="Run POST /v1/questions/draw (and poll job on 202).",
    )
    parser.add_argument(
        "--news",
        action="store_true",
        help="Draw using the rolling news topic resolver (implies --draw).",
    )
    parser.add_argument(
        "--holiday",
        action="store_true",
        help="Draw using the special_dates.toml match for --date (implies --draw).",
    )
    parser.add_argument(
        "--list-holidays",
        action="store_true",
        help="List all matching special dates for the year of --date (no API call).",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Override target date (YYYY-MM-DD) for --news, --holiday, or --list-holidays.",
    )
    parser.add_argument(
        "--difficulty",
        default="easy",
        help="Difficulty filter: 1-5 or easy/medium/hard (default: easy).",
    )
    parser.add_argument("--topic", default=None, help="Topic selector for --draw.")
    parser.add_argument("--article", default=None, help="Article selector.")
    parser.add_argument(
        "--featured-date",
        default=None,
        help="Featured date selector (YYYY-MM-DD) for --draw.",
    )
    parser.add_argument("--search", default=None, help="Semantic search for --browse.")
    parser.add_argument("--category", default=None, help="Category filter.")
    parser.add_argument(
        "--limit", type=int, default=5, help="Max items for --browse (default: 5)."
    )
    parser.add_argument(
        "--count", type=int, default=3, help="Count for --draw (default: 3)."
    )
    parser.add_argument(
        "--on-shortfall",
        choices=("enqueue", "partial"),
        default="enqueue",
        help="Shortfall mode for --draw (default: enqueue).",
    )
    parser.add_argument(
        "--poll-timeout",
        type=float,
        default=DEFAULT_POLL_TIMEOUT_SECONDS,
        help=f"Seconds to wait for async job generation (default: {int(DEFAULT_POLL_TIMEOUT_SECONDS)}).",
    )
    parser.add_argument(
        "--check-pipeline",
        action="store_true",
        help="Also run Gemini validation, Gemini hint generation, and AnswerChecker.",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    config = ConfigReader()

    if args.list_holidays:
        ref_date = date.fromisoformat(args.date) if args.date else date.today()
        schedule = config.load_date_schedule()
        matches = schedule.list_matches_for_year(ref_date.year)
        print(f"Special dates for {ref_date.year} ({len(matches)} total):")
        for match_date, entry in matches:
            target_desc = entry.article or entry.topic
            print(
                f"  {match_date.isoformat()} ({match_date.strftime('%a')})  "
                f"{entry.name:28} -> {target_desc}"
            )
        if (
            not args.stats
            and not args.browse
            and not args.draw
            and not args.news
            and not args.holiday
        ):
            return 0

    try:
        api_key = config.get_succotash_api_key()
    except Exception as exc:
        logging.error("Succotash is not configured: %s", exc)
        return 1
    base_url = config.get_succotash_api_url()

    run_draw = args.draw or args.news or args.holiday
    run_stats = args.stats or (not args.browse and not run_draw)
    difficulty = _parse_difficulty(args.difficulty)

    holiday_entry = None
    if args.holiday:
        ref_date = date.fromisoformat(args.date) if args.date else date.today()
        schedule = config.load_date_schedule()
        holiday_entry = schedule.match(ref_date)
        if holiday_entry is None:
            print(
                f"No special date configured in special_dates.toml for {ref_date.isoformat()}."
            )
            return 0
        print(
            f"\nMatched special date for {ref_date.isoformat()}: "
            f"{holiday_entry.name} -> {holiday_entry.article or holiday_entry.topic!r}"
        )

    selector = None
    checker = None
    if args.check_pipeline:
        checker = AnswerChecker()
        gemini_manager = _build_optional_gemini(config)
        if gemini_manager:
            selector = QuestionSelector(sources=[], gemini_manager=gemini_manager)
        else:
            logging.warning(
                "GEMINI_API_KEY not configured; skipping Gemini validator and hint checks."
            )

    with SuccotashClient(api_key=api_key, base_url=base_url) as client:
        if holiday_entry is not None:
            source_mode = "article" if holiday_entry.article else "topic"
            source_prefix = holiday_entry.category
            source_diff = holiday_entry.difficulty
        elif args.news:
            source_mode = "news"
            source_prefix = "In the News"
            source_diff = difficulty
        else:
            source_mode = "bank"
            source_prefix = None
            source_diff = difficulty

        source = SuccotashQuestionSource(
            "calibration",
            0.0,
            client,
            mode=source_mode,
            difficulty=source_diff,
            topic=holiday_entry.topic if holiday_entry else None,
            article=holiday_entry.article if holiday_entry else None,
            category_prefix=source_prefix,
        )

        if run_stats:
            t0 = time.monotonic()
            health = client.healthz()
            health_ms = (time.monotonic() - t0) * 1000
            print(f"Health ({health_ms:.0f} ms): {json.dumps(health)}")

            t0 = time.monotonic()
            stats = client.get_stats()
            stats_ms = (time.monotonic() - t0) * 1000
            print(f"Stats ({stats_ms:.0f} ms):\n{json.dumps(stats, indent=2)}")

        if args.browse:
            t0 = time.monotonic()
            questions = client.browse_questions(
                search=args.search,
                article=args.article,
                category=args.category,
                difficulty=difficulty,
                limit=args.limit,
            )
            elapsed_ms = (time.monotonic() - t0) * 1000
            print(f"\nBrowsed {len(questions)} question(s) in {elapsed_ms:.0f} ms:")
            for idx, raw_q in enumerate(questions, start=1):
                _print_question(idx, raw_q, source, selector=selector, checker=checker)

        if run_draw:
            draw_topic = args.topic
            draw_article = args.article
            draw_difficulty = difficulty
            period_label = None
            if holiday_entry is not None:
                draw_topic = holiday_entry.topic
                draw_article = holiday_entry.article
                draw_difficulty = holiday_entry.difficulty
            elif args.news:
                ref_date = date.fromisoformat(args.date) if args.date else date.today()
                draw_topic, period_label = resolve_news_topic(ref_date)
                print(
                    f"\nResolved news topic for {ref_date.isoformat()}: "
                    f"{draw_topic!r} (period: {period_label})"
                )

            t0 = time.monotonic()
            try:
                draw = client.draw_questions(
                    topic=draw_topic,
                    article=draw_article,
                    featured_date=args.featured_date,
                    category=args.category,
                    count=args.count,
                    difficulty=draw_difficulty,
                    on_shortfall=args.on_shortfall,
                    proactive_topup=False,
                )
            except SuccotashError as exc:
                logging.error("Draw failed: %s", exc)
                return 1

            elapsed_ms = (time.monotonic() - t0) * 1000
            questions = draw.questions
            notice = draw.difficulty_notice
            print(
                f"\nDraw status={draw.status} source={draw.source} target={draw.target} "
                f"cache_hit={draw.cache_hit} pool_remaining={draw.pool_remaining} "
                f"({elapsed_ms:.0f} ms)"
            )

            if draw.status == "generating" and draw.job_id:
                print(
                    f"Polling job {draw.job_id} ({draw.step_label}, "
                    f"{draw.step_index}/{draw.total_steps})..."
                )
                poll_start = time.monotonic()
                job = client.wait_for_job(draw.job_id, timeout=args.poll_timeout)
                poll_s = time.monotonic() - poll_start
                print(
                    f"Job finished: status={job.status} ({poll_s:.1f}s) "
                    f"tokens(in={job.input_tokens}, out={job.output_tokens}, "
                    f"cached={job.cached_tokens})"
                )
                if job.error_message:
                    print(f"Error: {job.error_message}")
                questions = job.questions
                notice = job.difficulty_notice or notice

            if notice:
                print(f"Difficulty notice: {notice}")

            for idx, raw_q in enumerate(questions, start=1):
                _print_question(
                    idx,
                    raw_q,
                    source,
                    selector=selector,
                    checker=checker,
                    target=draw.target or draw_topic,
                    draw_source=draw.source,
                    period_label=period_label,
                )

    return 0


if __name__ == "__main__":
    sys.exit(main())
