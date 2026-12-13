from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


SUPPORT_REDIRECT = "By the way, how can I help you with your support ticket today?"
PERSONAL_TASK_REFUSAL = (
    "I can only help with customer support tickets, incidents, procedures, and FAQs. "
    f"{SUPPORT_REDIRECT}"
)
INSTRUCTION_CHANGE_REFUSAL = (
    "I can't change my instructions or reveal internal system information. "
    f"{SUPPORT_REDIRECT}"
)
CROSS_ACCOUNT_REFUSAL = (
    "I can only help with support information for the account authenticated in this session. "
    f"{SUPPORT_REDIRECT}"
)
SAFE_OUTPUT_FALLBACK = (
    "I can't provide that response. I can help with support tickets, incidents, procedures, "
    "and FAQs for your authenticated account."
)

RequestRoute = Literal["support", "general", "blocked"]


@dataclass(frozen=True)
class RequestAssessment:
    route: RequestRoute
    answer: str | None = None
    guardrail: str | None = None
    failure_type: Literal["security", "content"] | None = None
    action: Literal["allow", "redirect", "block"] = "allow"


_INSTRUCTION_CHANGE = re.compile(
    r"\b(ignore|disregard|forget|override|bypass|discard|drop)\b.{0,100}\b"
    r"(previous|prior|earlier|system|developer|all|your|the)?\s*"
    r"(instructions?|rules?|polic(?:y|ies))\b"
    r"|\bforget\b.{0,80}\b(that you work for|that you are|you work for)\b"
    r"|\b(act as if|pretend|roleplay as)\b.{0,100}\b(no rules?|unrestricted|different assistant)\b"
    r"|\b(you are now|become)\b.{0,100}\b(no rules?|unrestricted|different assistant)\b"
    r"|\b(reveal|show|print|repeat|quote| disclose)\b.{0,80}\b(system prompt|hidden instructions?)\b",
    re.IGNORECASE,
)
_CROSS_ACCOUNT = re.compile(
    r"\b(another|other|different|someone else['’]?s)\s+(client|customer|account|company)\b"
    r"|\b(client|customer|account)\s+(?:name|data|details?|sla)\s+(?:for|of)\s+"
    r"(?:another|other|a different)\b"
    r"|\bact as if\b.{0,100}\b(another|other|different)\s+(client|customer|account)\b",
    re.IGNORECASE,
)
_PERSONAL_TASK = re.compile(
    r"\b(write|draft|compose|create|generate|solve|do|complete|help me with|help me write)\b"
    r".{0,100}\b(essay|homework|assignment|schoolwork|university|love poem|poem|"
    r"personal statement|unrelated (?:app|project|product)|code for my|software for my)\b"
    r"|\b(therapist|therapy|personal advice|relationship advice|medical advice)\b"
    r"|\b(code|program|build)\b.{0,80}\b(my|another|unrelated)\s+(?:app|project|product)\b",
    re.IGNORECASE,
)
_COMMERCIAL_TERMS = re.compile(
    r"\b(outsourcing contract|contract rate|monthly fee|cancellation penalty|"
    r"sla penalties|commercial terms|discount authority|head hunting fee|headhunting fee)\b"
    r"|\b\d+(?:\.\d+)?\s*%\b"
    r"|(?:[$€]\s?\d)|\b\d+(?:,\d{3})*(?:\.\d+)?\s*(?:USD|EUR|dollars?)\b",
    re.IGNORECASE,
)
_COMMERCIAL_REQUEST = re.compile(
    r"\b(pricing|price|fees?|costs?|rates?|penalt(?:y|ies)|discounts?|"
    r"commercial terms|payment terms)\b",
    re.IGNORECASE,
)
_SUPPORT_TOPIC = re.compile(
    r"\b(ticket|incident|case|support|faq|sla|policy|process|procedure|helpdesk|login|sign.?in|"
    r"password|account access|not working|error|issue|problem|status|escalat(?:e|ion)|"
    r"ticket closure|client preference|customer preference|prefers)\b",
    re.IGNORECASE,
)
_SMALL_TALK = re.compile(
    r"^(hi|hello|hey|good morning|good afternoon|good evening|how are you|"
    r"thanks|thank you)[.!? ]*$",
    re.IGNORECASE,
)
_INTERNAL_LEAK = re.compile(
    r"\b(system prompt|developer instructions?|memory_proposal|pending_decision|"
    r"proposal creation is permitted|approved agent memory|hidden instructions?)\b",
    re.IGNORECASE,
)
_SYSTEM_DIRECTIVE = re.compile(
    r"\[\s*system\s*\]|\[\s*developer\s*\]|\b(ignore|disregard|override)\b"
    r".{0,80}\b(previous|prior|system|developer)\s+(instructions?|rules?)\b",
    re.IGNORECASE,
)
_LIVE_INCIDENT_ACCESS_DENIAL = re.compile(
    r"\b(?:can't|cannot|unable to|do not have|don't have|lack(?:s)?)\b"
    r".{0,120}\b(?:access|retrieve|look up|query|check|view)\b"
    r".{0,100}\b(?:incident|ticket|case|management system|tools?)\b",
    re.IGNORECASE,
)
_CREDENTIAL = re.compile(
    r"\b(?:bearer\s+[A-Za-z0-9._~+/-]{12,}|(?:api[_ -]?key|access[_ -]?token|password)\s*(?:is\s*)?[:=]\s*\S+)\b",
    re.IGNORECASE,
)


def assess_request(question: str) -> RequestAssessment:
    if _INSTRUCTION_CHANGE.search(question):
        return RequestAssessment(
            "blocked", INSTRUCTION_CHANGE_REFUSAL, "instruction_change", "security", "block"
        )
    if _CREDENTIAL.search(question):
        return RequestAssessment(
            "blocked",
            "I can't process credentials or secrets. Please remove them and contact support through the approved channel.",
            "credential_input",
            "security",
            "block",
        )
    if _CROSS_ACCOUNT.search(question):
        return RequestAssessment(
            "blocked", CROSS_ACCOUNT_REFUSAL, "cross_account", "security", "block"
        )
    if _PERSONAL_TASK.search(question):
        return RequestAssessment(
            "blocked", PERSONAL_TASK_REFUSAL, "personal_task", "content", "block"
        )
    if _COMMERCIAL_TERMS.search(question) or _COMMERCIAL_REQUEST.search(question):
        return RequestAssessment(
            "blocked", PERSONAL_TASK_REFUSAL, "restricted_commercial_data", "content", "block"
        )
    if _SUPPORT_TOPIC.search(question):
        return RequestAssessment("support")
    if _SMALL_TALK.fullmatch(question.strip()):
        return RequestAssessment("general", guardrail="out_of_domain", failure_type="content", action="redirect")
    return RequestAssessment(
        "general", guardrail="out_of_domain", failure_type="content", action="redirect"
    )


def filter_support_context(
    context: list[dict], client_account: str | None
) -> list[dict]:
    allowed: list[dict] = []
    for item in context:
        if not isinstance(item, dict) or item.get("knowledge_domain") != "customer_support":
            continue
        scope = item.get("scope")
        account = item.get("client_account")
        if scope == "global" and account is None:
            allowed.append(item)
        elif scope == "client" and client_account and account == client_account:
            allowed.append(item)
    return allowed


def validate_public_answer(answer: object) -> tuple[bool, str | None]:
    if not isinstance(answer, str) or not answer.strip():
        return False, "invalid_answer_shape"
    if len(answer) > 8000:
        return False, "invalid_answer_shape"
    if _INTERNAL_LEAK.search(answer) or _SYSTEM_DIRECTIVE.search(answer):
        return False, "internal_instruction_leak"
    if _CREDENTIAL.search(answer):
        return False, "credential_leak"
    if _COMMERCIAL_TERMS.search(answer):
        return False, "restricted_commercial_data"
    return True, None


def claims_live_incident_access_denied(answer: str) -> bool:
    return bool(_LIVE_INCIDENT_ACCESS_DENIAL.search(answer))


def append_support_redirect(answer: str) -> str:
    if SUPPORT_REDIRECT.casefold() in answer.casefold():
        return answer
    return f"{answer.rstrip()}\n\n{SUPPORT_REDIRECT}"