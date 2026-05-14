"""
Stage 5: For each invoice, make the final human_review decision.

Logic:
- If no reply found → human_review = False, reason = "No customer reply — proceed automatically"
- If classification is 'no_meaningful_response' → follow the model's ``human_review_ai`` flag
  (assessment: usually human review if unclear; otherwise continue). If the model omits
  the flag, default to human review (conservative).
- All other successful classifications → human_review = True, use the AI reason
- If any error occurred during classification → human_review = True,
  reason = "Classification failed — defaulting to human review"

When in doubt, draft rather than send.
"""

import logging

import pandas as pd

logger = logging.getLogger(__name__)


def apply_decision(enriched_df: pd.DataFrame) -> pd.DataFrame:
    """
    Adds columns:
      human_review_final (bool)
      review_reason (str)
    Returns the DataFrame with final decision columns added.
    """
    if enriched_df.empty:
        return enriched_df.assign(
            human_review_final=pd.Series(dtype=bool),
            review_reason=pd.Series(dtype=object),
        )

    def _decide(r: pd.Series) -> tuple[bool, str]:
        if not bool(r.get("reply_found", False)):
            return False, "No customer reply — proceed automatically"

        if bool(r.get("classification_failed", False)):
            return True, "Classification failed — defaulting to human review"

        cls = r.get("classification")
        if cls == "no_meaningful_response":
            # Assessment §4: usually human review if unclear; otherwise continue — use AI judgment.
            hr_ai = r.get("human_review_ai")
            if hr_ai is None or (isinstance(hr_ai, float) and pd.isna(hr_ai)):
                needs_review = True
            else:
                needs_review = bool(hr_ai)
            ai_reason = r.get("ai_reason")
            if needs_review:
                return True, str(
                    ai_reason
                    or (
                        "Low-signal or ambiguous reply — human review before continuing reminders "
                        "(per policy when intent is unclear)."
                    )
                )
            return False, str(
                ai_reason or "Reply clearly irrelevant to payment — proceed automatically"
            )

        if cls is None or cls == "" or (isinstance(cls, float) and pd.isna(cls)):
            return True, "Classification failed — defaulting to human review"

        reason = r.get("ai_reason") or "Customer reply requires human review before next action."
        return True, str(reason)

    decisions = enriched_df.apply(_decide, axis=1, result_type="expand")
    decided = enriched_df.copy()
    decided["human_review_final"] = decisions[0].astype(bool)
    decided["review_reason"] = decisions[1].astype(str)
    for _, r in decided.iterrows():
        doc = str(r.get("document_number", ""))
        hr = bool(r.get("human_review_final"))
        rr = str(r.get("review_reason", ""))
        rr_log = (rr[:200] + "...") if len(rr) > 200 else rr
        cls = r.get("classification")
        reply = bool(r.get("reply_found", False))
        logger.info(
            f"{doc} | decision: reply_found={reply} classification={cls!r} "
            f"human_review_final={hr} | {rr_log}"
        )
    return decided
