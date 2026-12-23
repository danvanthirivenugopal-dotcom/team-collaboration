"""
Public Feedback & Sentiment Classification Service:
- Text-primary sentiment classification (POSITIVE, NEGATIVE, NEUTRAL_SUGGESTION, MIXED, NEEDS_REVIEW)
- Validation, XSS payload rejection, spam & duplicate-submission prevention
- Private email isolation (public payloads never expose email addresses)
- Live MySQL counts & admin moderation audit logging
"""
from datetime import datetime, timedelta, timezone
import hashlib
import re
from typing import Optional

from fastapi import HTTPException, Request, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.database.models import FeedbackComment, User
from backend.services.audit_service import log_audit

_POSITIVE_PHRASES = (
    "easy to use",
    "very useful",
    "well designed",
    "works great",
    "works well",
    "highly accurate",
    "super fast",
    "user friendly",
    "smooth experience",
    "great performance",
    "good performance",
    "good design",
    "clean interface",
    "fast check-in",
    "fast check in",
)

_NEGATIVE_PHRASES = (
    "not working",
    "does not work",
    "doesn't work",
    "isn't working",
    "is not working",
    "was not working",
    "wasn't working",
    "never works",
    "not accurate",
    "not good",
    "not useful",
    "not easy",
    "not fast",
    "needs improvement",
    "need improvement",
    "needs to improve",
    "too slow",
    "very slow",
    "camera is slow",
    "login problem",
    "login problems",
    "login issue",
    "login issues",
    "login error",
    "failed to",
    "unable to",
    "cannot login",
    "can't login",
    "stopped working",
    "keeps crashing",
    "has bugs",
)

_SUGGESTION_PHRASES = (
    "add an",
    "add a",
    "add more",
    "add additional",
    "please add",
    "would be nice",
    "feature request",
    "new feature",
    "more features",
    "export feature",
    "additional reports",
    "improve dashboard",
    "introduce more",
)

_POSITIVE_WORDS = frozenset({
    "excellent", "great", "good", "nice", "awesome", "amazing", "love", "loved",
    "helpful", "useful", "accurate", "fast", "quick", "smooth", "clean", "reliable",
    "secure", "responsive", "intuitive", "impressive", "fantastic", "wonderful",
    "perfect", "best", "satisfied", "recommend", "seamless", "friendly", "efficient",
})

_NEGATIVE_WORDS = frozenset({
    "bug", "bugs", "error", "errors", "crash", "crashes", "crashing", "slow",
    "incorrect", "wrong", "inaccurate", "broken", "fail", "fails", "failed",
    "failure", "problem", "problems", "issue", "issues", "poor", "bad",
    "terrible", "awful", "horrible", "lag", "laggy", "freeze", "freezes",
    "freezing", "useless", "unusable", "stuck", "glitch", "glitches",
    "delayed", "timeout", "unresponsive", "worst", "broken", "confusing",
})

_SUGGESTION_WORDS = frozenset({
    "add", "export", "feature", "features", "improve", "improvement", "introduce",
    "suggest", "suggestion", "suggestions", "report", "reports", "additional",
    "wishlist", "option", "options", "support", "include", "enhance", "enhancement",
})

_CONTRAST_MARKERS = ("but", "however", "though", "although", "yet", "except")

_XSS_PATTERN = re.compile(r"(<\s*script|javascript\s*:|on\w+\s*=|<\s*iframe|<\s*object|<\s*embed)", re.IGNORECASE)
_URL_PATTERN = re.compile(r"(https?://|www\.)", re.IGNORECASE)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def sanitize_feedback_text(text: str) -> str:
    """Normalize whitespace and strip dangerous control characters."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text or "")
    return re.sub(r"[ \t]+", " ", cleaned).strip()


def validate_feedback_input(author_name: str, comment_text: str) -> tuple[str, str]:
    """Validate required fields and reject XSS, link spam, and repeated-character flooding."""
    name = sanitize_feedback_text(author_name)
    body = sanitize_feedback_text(comment_text)
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Please enter your name (at least 2 characters).")
    if len(name) > 120:
        raise HTTPException(status_code=400, detail="Name must be 120 characters or fewer.")
    if len(body) < 5:
        raise HTTPException(status_code=400, detail="Please enter a comment or suggestion (at least 5 characters).")
    if len(body) > 1500:
        raise HTTPException(status_code=400, detail="Comment must be 1500 characters or fewer.")

    if _XSS_PATTERN.search(name) or _XSS_PATTERN.search(body):
        raise HTTPException(status_code=400, detail="HTML scripts or executable markup are not permitted in feedback.")
    if len(_URL_PATTERN.findall(body)) >= 2:
        raise HTTPException(status_code=400, detail="Multiple external links are blocked as potential spam.")
    if re.search(r"(.)\1{6,}", body):
        raise HTTPException(status_code=400, detail="Comment rejected by spam filter (repeated character flooding).")

    tokens = re.findall(r"[a-z0-9']+", body.lower())
    if len(tokens) >= 6 and len(set(tokens)) <= 2:
        raise HTTPException(status_code=400, detail="Comment rejected by spam filter (repetitive content).")

    return name, body


def compute_feedback_hash(author_name: str, comment_text: str) -> str:
    norm = f"{author_name.strip().lower()}|{re.sub(r'\\s+', ' ', comment_text.strip().lower())}"
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def classify_feedback_sentiment(comment_text: str, rating: int = 5) -> tuple[str, float]:
    """
    Text-primary sentiment classifier separating POSITIVE, NEGATIVE, NEUTRAL_SUGGESTION, MIXED, and NEEDS_REVIEW.
    Star rating is used strictly as secondary disambiguator when text signals tie or are borderline.
    """
    low = (comment_text or "").lower()
    masked = low
    neg_hits = 0
    pos_hits = 0
    sug_hits = 0

    for phrase in _NEGATIVE_PHRASES:
        if phrase in masked:
            neg_hits += 2
            masked = masked.replace(phrase, " ")

    for phrase in _POSITIVE_PHRASES:
        if phrase in masked:
            pos_hits += 2
            masked = masked.replace(phrase, " ")

    for phrase in _SUGGESTION_PHRASES:
        if phrase in low:
            sug_hits += 2

    tokens = re.findall(r"[a-z']+", masked)
    negators = {"not", "no", "never", "neither", "isn't", "wasn't", "doesn't", "don't", "didn't", "can't", "cannot", "hardly"}
    for i, tok in enumerate(tokens):
        prev_neg = i > 0 and tokens[i - 1] in negators
        if tok in _POSITIVE_WORDS:
            if prev_neg:
                neg_hits += 2
            else:
                pos_hits += 1
        elif tok in _NEGATIVE_WORDS:
            if prev_neg:
                pos_hits += 1
            else:
                neg_hits += 1
        if tok in _SUGGESTION_WORDS:
            sug_hits += 1

    has_contrast = any(re.search(rf"\b{m}\b", low) for m in _CONTRAST_MARKERS)

    # 1. Mixed feedback (both genuine praise AND genuine complaint/weakness)
    if pos_hits >= 1 and neg_hits >= 1:
        if has_contrast or (pos_hits >= 2 and neg_hits >= 2) or ("needs improvement" in low or "need improvement" in low):
            return "MIXED", 0.86
        if neg_hits > pos_hits + 1:
            return "NEGATIVE", 0.78
        if pos_hits > neg_hits + 1:
            return "POSITIVE", 0.78
        return "MIXED", 0.72

    # 2. Constructive neutral suggestions (e.g. "Add an export feature", "Improve dashboard design")
    if sug_hits >= 1 and neg_hits == 0 and pos_hits == 0:
        return "NEUTRAL_SUGGESTION", 0.88

    # 3. Clear positive comment
    if pos_hits >= 1 and neg_hits == 0:
        conf = min(0.98, 0.76 + 0.06 * pos_hits + (0.05 if rating >= 4 else 0.0))
        return "POSITIVE", round(conf, 2)

    # 4. Clear negative comment
    if neg_hits >= 1 and pos_hits == 0:
        conf = min(0.98, 0.76 + 0.06 * neg_hits + (0.05 if rating <= 2 else 0.0))
        return "NEGATIVE", round(conf, 2)

    # 5. Ambiguous / zero strong text signals -> NEEDS_REVIEW (unless clear extreme rating & multi-word hint)
    return "NEEDS_REVIEW", 0.42


def submit_public_feedback(
    db: Session,
    *,
    author_name: Optional[str],
    author_email: Optional[str],
    rating: int,
    comment_text: str,
    current_user: Optional[User] = None,
) -> FeedbackComment:
    raw_name = current_user.full_name if current_user else (author_name or "")
    raw_email = current_user.email if current_user else (str(author_email).strip() if author_email else None)
    clean_name, clean_body = validate_feedback_input(raw_name, comment_text)

    chash = compute_feedback_hash(clean_name, clean_body)
    recent_cutoff = _utc_now() - timedelta(minutes=10)
    dup = (
        db.query(FeedbackComment.id)
        .filter(FeedbackComment.content_hash == chash, FeedbackComment.created_at >= recent_cutoff)
        .first()
    )
    if dup:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Duplicate submission detected: this feedback was already posted.",
        )

    category, confidence = classify_feedback_sentiment(clean_body, rating=rating)
    mod_stat = "FLAGGED" if category == "NEEDS_REVIEW" else "AUTO_PUBLISHED"

    row = FeedbackComment(
        user_id=current_user.id if current_user else None,
        author_name=clean_name[:120],
        author_email=raw_email[:191] if raw_email else None,
        rating=int(rating),
        comment_text=clean_body,
        status="Approved",
        sentiment_category=category,
        classification_confidence=confidence,
        visibility_status="PUBLIC",
        moderation_status=mod_stat,
        content_hash=chash,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def serialize_public_feedback(row: FeedbackComment) -> dict:
    """Public serializer — strictly omits author_email, user_id, and moderation internals."""
    return {
        "id": row.id,
        "author_name": row.author_name,
        "rating": int(row.rating),
        "comment_text": row.comment_text,
        "sentiment_category": row.sentiment_category,
        "classification_confidence": row.classification_confidence,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def get_public_feedback_summary(db: Session) -> dict:
    """Live MySQL counters across publicly visible feedback using a single GROUP BY query."""
    from sqlalchemy import func
    rows = (
        db.query(FeedbackComment.sentiment_category, func.count(FeedbackComment.id))
        .filter(FeedbackComment.visibility_status == "PUBLIC")
        .group_by(FeedbackComment.sentiment_category)
        .all()
    )
    counts = {cat: int(cnt) for cat, cnt in rows}
    total_public = sum(counts.values())
    positive = counts.get("POSITIVE", 0)
    negative = counts.get("NEGATIVE", 0)
    neutral_suggestions = counts.get("NEUTRAL_SUGGESTION", 0)
    mixed = counts.get("MIXED", 0)
    needs_review = counts.get("NEEDS_REVIEW", 0)
    return {
        "total_public": int(total_public),
        "positive": int(positive),
        "negative": int(negative),
        "neutral_suggestions": int(neutral_suggestions),
        "mixed": int(mixed),
        "needs_review": int(needs_review),
        "suggestions_and_other": int(neutral_suggestions + mixed + needs_review),
    }


def list_public_feedback(
    db: Session,
    *,
    category: str = "ALL",
    limit: int = 500,
    offset: int = 0,
) -> list[dict]:
    """Return publicly visible feedback newest-first, optionally filtered by category group."""
    q = db.query(FeedbackComment).filter(FeedbackComment.visibility_status == "PUBLIC")
    cat = (category or "ALL").upper().strip()
    if cat == "POSITIVE":
        q = q.filter(FeedbackComment.sentiment_category == "POSITIVE")
    elif cat == "NEGATIVE":
        q = q.filter(FeedbackComment.sentiment_category == "NEGATIVE")
    elif cat in ("SUGGESTIONS_OTHER", "OTHER", "SUGGESTIONS"):
        q = q.filter(FeedbackComment.sentiment_category.in_(["NEUTRAL_SUGGESTION", "MIXED", "NEEDS_REVIEW"]))
    elif cat in ("NEUTRAL_SUGGESTION", "MIXED", "NEEDS_REVIEW"):
        q = q.filter(FeedbackComment.sentiment_category == cat)

    rows = (
        q.order_by(FeedbackComment.created_at.desc(), FeedbackComment.id.desc())
        .offset(max(0, int(offset)))
        .limit(max(1, min(1000, int(limit))))
        .all()
    )
    return [serialize_public_feedback(r) for r in rows]


def moderate_feedback_entry(
    db: Session,
    *,
    actor: User,
    comment_id: int,
    sentiment_category: Optional[str] = None,
    visibility_status: Optional[str] = None,
    status_legacy: Optional[str] = None,
    request: Optional[Request] = None,
) -> FeedbackComment:
    row = db.query(FeedbackComment).filter(FeedbackComment.id == comment_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Feedback entry not found.")

    changes: list[str] = []
    now = _utc_now()

    if status_legacy is not None:
        if status_legacy not in ("Approved", "Rejected", "Pending"):
            raise HTTPException(status_code=400, detail="Invalid status.")
        changes.append(f"status:{row.status}->{status_legacy}")
        row.status = status_legacy
        if status_legacy == "Approved":
            row.visibility_status = "PUBLIC"
            row.moderation_status = "APPROVED"
        elif status_legacy == "Rejected":
            row.visibility_status = "HIDDEN"
            row.moderation_status = "HIDDEN_BY_ADMIN"

    if sentiment_category is not None:
        if sentiment_category not in ("POSITIVE", "NEGATIVE", "NEUTRAL_SUGGESTION", "MIXED", "NEEDS_REVIEW"):
            raise HTTPException(status_code=400, detail="Invalid sentiment category.")
        if row.sentiment_category != sentiment_category:
            changes.append(f"sentiment:{row.sentiment_category}->{sentiment_category}")
            row.sentiment_category = sentiment_category
            row.classification_confidence = 1.0

    if visibility_status is not None:
        if visibility_status not in ("PUBLIC", "HIDDEN"):
            raise HTTPException(status_code=400, detail="Invalid visibility status.")
        if row.visibility_status != visibility_status:
            changes.append(f"visibility:{row.visibility_status}->{visibility_status}")
            row.visibility_status = visibility_status
            if visibility_status == "HIDDEN":
                row.moderation_status = "HIDDEN_BY_ADMIN"
                row.status = "Rejected"
            else:
                row.moderation_status = "RESTORED"
                row.status = "Approved"

    row.moderated_by = actor.id
    row.moderated_at = now
    log_audit(
        db,
        action="FEEDBACK_MODERATED",
        details=f"Comment #{row.id}: " + (", ".join(changes) if changes else "reviewed"),
        actor_user_id=actor.id,
        severity="SECURITY" if row.visibility_status == "HIDDEN" else "INFO",
        request=request,
    )
    db.commit()
    db.refresh(row)
    return row
