"""One-off backfill to grant Day 1 Mystery Boxes to active-season players."""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.database import Database
from src.cfg.main import ConfigReader
from src.core.data_manager import DataManager
from src.core.game_reducer import DailyGameReducer, DailyPlayerState


def grant_day1_boxes(db_path: str, dry_run: bool = False) -> dict[str, str]:
    config = ConfigReader()
    db = Database(db_path)
    try:
        dm = DataManager(db, config.get("JBOT_TIMEZONE"))
        reducer = DailyGameReducer(config)

        season = dm.get_current_season()
        if season is None:
            raise RuntimeError("No active season found.")

        season_scores = dm.get_season_scores(season.season_id, limit=10000)
        if not season_scores:
            print(f"No players found in active season '{season.season_name}'.")
            return {}

        standings_scores = {str(s.player_id): s.points for s in season_scores}
        today_info = dm.get_todays_daily_question()
        today_dq_id = today_info[1] if today_info else None

        if today_dq_id is not None:
            grant_dq_id = dm.get_previous_daily_question_id(today_dq_id)
        else:
            rows = db.execute_query(
                "SELECT id FROM daily_questions ORDER BY id DESC LIMIT 1"
            )
            grant_dq_id = rows[0]["id"] if rows else None

        banks = dm.get_all_item_banks()
        already_granted = {pid for pid, bank in banks.items() if bank}
        if grant_dq_id is not None:
            already_granted |= dm.get_item_grant_user_ids(grant_dq_id)

        daily_state = {
            pid: DailyPlayerState(guesses_count=1) for pid in standings_scores
        }
        settlement = reducer.settle_mystery_boxes(
            banks,
            daily_state,
            streak_resets=(),
            standings_scores=standings_scores,
            already_granted=already_granted,
        )

        counts: dict[str, int] = {}
        for item in settlement.granted_items.values():
            counts[item] = counts.get(item, 0) + 1

        print(
            f"Season: {season.season_name} (id={season.season_id}) | "
            f"Eligible: {len(standings_scores)} | "
            f"Granted: {len(settlement.granted_items)} | "
            f"Skipped: {len(standings_scores) - len(settlement.granted_items)}"
        )
        print(f"Item distribution: {counts}")
        print(
            f"Audit question_id: {grant_dq_id} | "
            f"Today's snapshot question_id: {today_dq_id}"
        )

        if dry_run:
            print("Dry run: no database changes written.")
            return settlement.granted_items

        with dm.transaction():
            for pid, new_bank in settlement.item_banks.items():
                if new_bank == banks.get(pid, []):
                    continue
                dm.set_item_bank(pid, new_bank)
                if today_dq_id is not None:
                    db.execute_update(
                        "UPDATE daily_player_states SET item_bank = ? "
                        "WHERE daily_question_id = ? AND player_id = ?",
                        (json.dumps(new_bank), today_dq_id, pid),
                    )
            for pid, item in settlement.granted_items.items():
                dm.log_powerup_usage(pid, f"item_grant:{item}", None, grant_dq_id)

        print("Committed Mystery Box grants to database.")
        return settlement.granted_items
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Grant Day 1 Mystery Boxes to all active-season players."
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("JBOT_DB_PATH", "jbot.db"),
        help="Path to SQLite database (default: JBOT_DB_PATH or jbot.db)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview rolls without modifying the database.",
    )
    args = parser.parse_args()
    grant_day1_boxes(args.db, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
