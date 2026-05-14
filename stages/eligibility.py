"""
Stage 3: Split the clean DataFrame into reminder stage buckets.

Rules:
- Aging Days == 4  → Initial Reminder
- Aging Days == 6  → 1st Reminder
- Aging Days == 8  → 2nd Reminder
- Aging Days == 10 → 3rd Reminder
- Aging Days > 10  → Escalation
- Any other Aging Days > 0 → Ignored this run (no reminder email)

IMPORTANT: Aging Days > 10 = Escalation. This includes values like 11, 14, 17, 18, etc.
Only exact matches 4, 6, 8, 10 are reminder buckets. Values such as 5, 7, and 9 are
neither exact matches nor > 10, so they go to the ``ignored`` bucket for this run (along with
any other positive aging day that is not 4, 6, 8, 10, or >10).

Returns a dict with keys:
  'initial', 'first', 'second', 'third', 'escalation', 'ignored'
Each value is a DataFrame. CSV snapshots are written under outputs/.
"""

import logging
from pathlib import Path

import pandas as pd

from config import OUTPUT_DIR

logger = logging.getLogger(__name__)

_BUCKET_FILES = {
    "initial": "initial_reminder.csv",
    "first": "first_reminder.csv",
    "second": "second_reminder.csv",
    "third": "third_reminder.csv",
    "escalation": "escalation.csv",
    "ignored": "ignored.csv",
}


def split_into_buckets(df: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """
    Assign each row to exactly one reminder bucket and persist bucket CSVs.

    Parameters
    ----------
    df : pd.DataFrame
        Preprocessed AR data with an ``aging_days`` column.

    Returns
    -------
    dict[str, pd.DataFrame]
        Keys: initial, first, second, third, escalation, ignored.
    """
    out_dir = Path(OUTPUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)

    ad = df["aging_days"].astype(int)

    # Exact-match buckets; everything else >0 either escalates (>10) or is ignored this run.
    initial = df[ad == 4].copy()
    first = df[ad == 6].copy()
    second = df[ad == 8].copy()
    third = df[ad == 10].copy()
    escalation = df[ad > 10].copy()
    # In-between positive aging days (e.g. 1–3, 5, 7, 9) are not exact reminder
    # thresholds and are not >10, so they receive no automated reminder this run.
    # Values strictly greater than 10 always go to escalation.
    ignored = df[(ad > 0) & ~ad.isin([4, 6, 8, 10]) & (ad <= 10)].copy()

    buckets: dict[str, pd.DataFrame] = {
        "initial": initial,
        "first": first,
        "second": second,
        "third": third,
        "escalation": escalation,
        "ignored": ignored,
    }

    for key, bucket_df in buckets.items():
        fname = _BUCKET_FILES[key]
        bucket_df.to_csv(out_dir / fname, index=False)
        logger.info(f"Bucket '{key}' ({fname}): {len(bucket_df)} record(s)")

    n_actionable = sum(len(buckets[k]) for k in ("initial", "first", "second", "third", "escalation"))
    logger.info(
        f"Eligibility: {n_actionable} row(s) in reminder/escalation queues; "
        f"{len(buckets['ignored'])} ignored this run (from {len(df)} preprocessed row(s))"
    )

    return buckets
