from enum import Enum


class CandidateState(str, Enum):
    CREATED = "created"
    RULES_PENDING = "rules_pending"
    RULES_ACCEPTED = "rules_accepted"
    QUICK_QUESTIONS = "quick_questions"
    CHATTING = "chatting"
    TYPING = "typing"
    CONNECTION = "connection"
    UPLOADS = "uploads"
    ADVANCED = "advanced"
    SCORING = "scoring"
    DECIDED = "decided"


class Decision(str, Enum):
    PRE_ACCEPTED = "pre_accepted"
    REFUSED = "refused"
    MANUAL_REVIEW = "manual_review"
