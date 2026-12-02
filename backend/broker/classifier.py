"""Deterministic task rules over trusted sanitized text; no provider or quality claims."""

import re
from enum import StrEnum

from backend.broker.validators import MAX_RESPONSE_CHARS, ResponseConstraints
from backend.contracts import ContractModel, TaskCategory
from backend.privacy.sanitized_payload import SanitizedPayload


class ClassificationError(ValueError):
    """Safe invalid classification input; source content is never attached."""


class ClassificationReason(StrEnum):
    USER_HINT = "user_hint"
    REQUIRED_FIELDS = "required_fields"
    SHAPE_CONSTRAINT = "shape_constraint"
    EXTRACTION_CUE = "extraction_cue"
    CODE_CUE = "code_cue"
    SUMMARY_CUE = "summary_cue"
    LABEL_CUE = "label_cue"
    REASONING_CUE = "reasoning_cue"
    QA_FALLBACK = "qa_fallback"


class TaskClassification(ContractModel):
    task: TaskCategory
    reason: ClassificationReason


_FLAGS = re.IGNORECASE | re.DOTALL

# Weighted signals. Each match adds its weight to one task; the highest total
# wins and ties go to _PRECEDENCE. Strong, specific phrases weigh 3; softer
# topical cues 2; a bare "why"/"compare" only 1 so a code question that happens
# to ask "why" still lands on the code model. Measured with
# scripts/eval_classifier.py; keep that accuracy from regressing.
# An explicit output format outranks the topic: only FORMAT answers get the
# structural (e.g. valid-JSON) check, so "summarise this in JSON" must land here.
_FORMAT_EXPLICIT = re.compile(
    r"\b(?:json\s+schema|(?:as|in)\s+(?:valid\s+)?(?:json|csv|yaml|xml|markdown))\b"
    r"|\bonly\s+(?:with|in|as)\s+(?:json|csv|yaml|xml|markdown)\b",
    _FLAGS,
)
_FORMAT = re.compile(
    r"\b(?:return|respond|reply|output|format|produce|give|make|put|rewrite|convert|answer"
    r"|present|lay\s+out|turn|show|display|organi[sz]e)\b.{0,80}"
    r"\b(?:json|csv|xml|yaml|table|bullets?|bullet\s+points?|bulleted\s+list"
    r"|numbered\s+list|markdown)\b",
    _FLAGS,
)
_CODE_REQUEST = re.compile(
    r"```|\b(?:write|implement|debug|fix|refactor|generate|review|explain|produce|create"
    # Verb and code noun must be in the same instruction: never across a colon
    # into supplied material (a passage *about* compilers is not a code task).
    r"|build|complete|optimi[sz]e|convert|port|test)\b[^:\n]{0,100}"
    r"\b(?:code|function|script|program|class|method|module|component|query|loop"
    r"|python|javascript|typescript|sql|rust|java|c\+\+|golang|bash|regex|unit\s+tests?)\b",
    _FLAGS,
)
_CODE_SYNTAX = re.compile(
    r"`[^`\n]+`"
    r"|\bdef\s+\w+\s*\(|\bclass\s+\w+\s*[(:]"
    r"|^\s*import\s+[\w.]+(?:\s+as\s+\w+)?\s*$|^\s*from\s+[\w.]+\s+import\s"
    r"|\bfunction\s*\w*\s*\(|=>|\w+\.\w+\(|\b\w+\s*=\s*[\[{(\d'\"]"
    r"|\b\w+\.(?:py|js|ts|tsx|java|cpp|rs|go|rb|sh|sql)\b",
    _FLAGS | re.MULTILINE,
)
_CODE_ERROR = re.compile(
    r"\b\w*(?:Error|Exception)\b|\btraceback\b|\bstack\s*trace\b|\bseg(?:mentation)?\s*fault"
    r"|\bcompil(?:e|er|ation)\s+error\b|\bnull\s*pointer\b|\bundefined is not\b",
    re.DOTALL,
)
_CODE_TOPIC = re.compile(
    r"\b(?:python|javascript|typescript|java|sql|rust|golang|c\+\+|c\s+program|bash|regex"
    r"|css|html|react|node(?:\.js)?|pandas|numpy|django|flask|git|pip|npm|api|div"
    r"|js|ts|docker|kubernetes|k8s|container|endpoint|json\.\w+"
    r"|list\s+comprehension|time\s+complexity|unit\s+tests?|compiler|debugger)\b",
    _FLAGS,
)
_CODE_WEAK = re.compile(r"\b(?:bug|crash(?:es|ing)?|error|fix:|loop)\b", _FLAGS)

_EXTRACT_STRONG = re.compile(r"\b(?:extract|extraction|pull\s+out|pick\s+out)\b", _FLAGS)
_EXTRACT_LIST = re.compile(
    r"\b(?:list|find|identify|get|grab|which)\b.{0,50}\b(?:all|every|each|the|of)\b.{0,60}"
    r"\b(?:from|in|mentioned)\b"
    r"|\bmentioned\b|\b(?:named|listed)\s+in\b|\baction\s+items\b|\bpull\b.{0,40}\bout\b"
    r"|\bfrom\s+(?:this|these|the\s+following|the)\s+(?:text|message|sentence|paragraph|receipt"
    r"|notes|email|document|passage|list)\b.{0,30}\b(?:list|find|get|give|name)\b",
    _FLAGS,
)
_EXTRACT_RECORD = re.compile(
    r"\bjson\s+(?:object\s+)?(?:with\s+(?:the\s+)?keys|containing|that\s+contains)\b", _FLAGS
)
_SOURCE_TEXT = re.compile(
    r"\bfrom\s+the\s+(?:sentence|text|passage|paragraph|message)\s+below\b|^\s*read\s*:", _FLAGS
)

_SUMMARY_STRONG = re.compile(r"\b(?:summari[sz]e|summary|condense|abridge)\b", _FLAGS)
_SUMMARY_SOFT = re.compile(
    r"\btl;?dr\b|\bkey\s+points\b|\bmain\s+(?:idea|points?|takeaways?)\b|\btakeaways\b"
    r"|\bsum\s+up\b|\brecap\b|\boverview\b|\bshorten\b|\bgist\b|\bin\s+(?:one|a\s+few)\s+"
    r"(?:sentence|lines?)\b|\bone\s+concise\s+sentence\b"
    r"|\bboil\s+(?:it|this|that)\s+down\b"
    r"|\bin\s+(?:two|three|four|five|\d)\s+(?:sentences|lines|bullets)\b"
    r"|\bwhat\s+is\s+(?:this|the)\s+(?:document|article|email|letter|story|text|post)\s+about\b",
    _FLAGS,
)

# A summary request that points at supplied material outweighs topic words
# inside that material.
_SUMMARY_SOURCE = re.compile(
    r"\b(?:this|the|following)\s+(?:passage|article|paragraph|text|chapter|report|thread)\b",
    _FLAGS,
)

_LABEL_STRONG = re.compile(
    r"\b(?:classify|classification|categori[sz]e|label)\b"
    r"|\b(?:choose|select|return)\s+(?:exactly\s+)?one\s+(?:of|label)\b",
    _FLAGS,
)
_LABEL_SOFT = re.compile(
    r"\bsentiment\b|\bpositive\s+or\s+negative\b|\bspam\b|\b(?:which|what)\s+category\b"
    r"|\btag\s+(?:this|these|each)\b|\bfact\s+or\s+opinion\b|\btone\s+of\b"
    # A closed set of options ("high, medium or low") is a labelling request.
    r"|\b\w+,\s*\w+,?\s+or\s+\w+\b"
    r"|\b(?:sarcastic|toxic|offensive|rude|formal|informal)\b"
    r"|\bsort\b.{0,40}\binto\b|\brate\b.{0,40}\bas\b"
    r"|\b(?:detect|identify|which|what)\s+(?:the\s+)?language\b",
    _FLAGS,
)

_REASON_STRONG = re.compile(
    r"\b(?:reasoning|deduce|derive|prove|solve|calculate)\b|\bstep[ -]by[ -]step\b"
    r"|\bthink\s+(?:through|carefully)\b|\b(?:work|figure)\s+out\b",
    _FLAGS,
)
_REASON_MATH = re.compile(
    r"\d\s*[×*/+^]\s*\d|\d\s+[-−]\s+\d|\b\d+\s+(?:times|plus|minus|divided\s+by|multiplied\s+by)"
    r"\s+\d|\d+(?:\.\d+)?\s*%\s+of\b|\b\d*[a-z]\s*[+\-]\s*\d+\s*=\s*\d",
    _FLAGS,
)
_REASON_SOFT = re.compile(
    r"\bhow\s+(?:many|much|long|far)\b|\bpros\s+and\s+cons\b|\bweigh\s+(?:it\s+)?up\b"
    r"|\bwhich\s+is\s+(?:heavier|lighter|bigger|smaller|faster|better|cheaper)\b"
    r"|\b\d+(?:\.\d+)?\s*(?:mph|km/h|kph|miles|km)\b"
    r"|\bnext\s+number\b|\b\d+,\s*\d+,\s*\d+,",
    _FLAGS,
)
_REASON_WEAK = re.compile(r"\b(?:why|compare|reason)\b", _FLAGS)

_SIGNALS: tuple[tuple[TaskCategory, re.Pattern[str], int], ...] = (
    (TaskCategory.FORMAT, _FORMAT_EXPLICIT, 5),
    (TaskCategory.FORMAT, _FORMAT, 3),
    (TaskCategory.CODE, _CODE_REQUEST, 3),
    (TaskCategory.CODE, _CODE_SYNTAX, 3),
    (TaskCategory.CODE, _CODE_ERROR, 3),
    (TaskCategory.CODE, _CODE_TOPIC, 2),
    (TaskCategory.CODE, _CODE_WEAK, 1),
    (TaskCategory.EXTRACT, _EXTRACT_STRONG, 3),
    (TaskCategory.EXTRACT, _EXTRACT_LIST, 2),
    (TaskCategory.EXTRACT, _EXTRACT_RECORD, 2),
    (TaskCategory.EXTRACT, _SOURCE_TEXT, 2),
    (TaskCategory.SUMMARISE, _SUMMARY_STRONG, 3),
    (TaskCategory.SUMMARISE, _SUMMARY_SOFT, 2),
    (TaskCategory.SUMMARISE, _SUMMARY_SOURCE, 1),
    (TaskCategory.CLASSIFY, _LABEL_STRONG, 3),
    (TaskCategory.CLASSIFY, _LABEL_SOFT, 2),
    (TaskCategory.REASON, _REASON_STRONG, 3),
    (TaskCategory.REASON, _REASON_MATH, 3),
    (TaskCategory.REASON, _REASON_SOFT, 2),
    (TaskCategory.REASON, _REASON_WEAK, 1),
)
# Tie-break order (the previous first-match order), most specific first.
_PRECEDENCE: tuple[TaskCategory, ...] = (
    TaskCategory.FORMAT,
    TaskCategory.CODE,
    TaskCategory.EXTRACT,
    TaskCategory.SUMMARISE,
    TaskCategory.CLASSIFY,
    TaskCategory.REASON,
)
_REASONS: dict[TaskCategory, ClassificationReason] = {
    TaskCategory.FORMAT: ClassificationReason.SHAPE_CONSTRAINT,
    TaskCategory.CODE: ClassificationReason.CODE_CUE,
    TaskCategory.EXTRACT: ClassificationReason.EXTRACTION_CUE,
    TaskCategory.SUMMARISE: ClassificationReason.SUMMARY_CUE,
    TaskCategory.CLASSIFY: ClassificationReason.LABEL_CUE,
    TaskCategory.REASON: ClassificationReason.REASONING_CUE,
}


def score_tasks(text: str) -> dict[TaskCategory, int]:
    """Per-task signal totals for already-sanitized text (no text is retained)."""
    totals: dict[TaskCategory, int] = {}
    for task, pattern, weight in _SIGNALS:
        if pattern.search(text):
            totals[task] = totals.get(task, 0) + weight
    return totals


def classify_task(
    payload: SanitizedPayload,
    task_hint: TaskCategory | None = None,
    constraints: ResponseConstraints | None = None,
) -> TaskClassification:
    """Hint → required fields → explicit shape → weighted text signals → QA.

    These are transparent category heuristics. No text or tokens are returned,
    and the classification never grants permission to use a provider.
    """
    try:
        if not isinstance(payload, SanitizedPayload) or not payload.is_trusted:
            raise ClassificationError("Trusted sanitized input is required")
        SanitizedPayload.model_validate(payload.model_dump())
        if task_hint is not None and not isinstance(task_hint, TaskCategory):
            raise ClassificationError("Invalid task hint")
        if constraints is not None and not isinstance(constraints, ResponseConstraints):
            raise ClassificationError("Invalid response constraints")
        spec = ResponseConstraints.model_validate(
            ResponseConstraints().model_dump()
            if constraints is None
            else constraints.model_dump(warnings=False)
        )
    except (AttributeError, TypeError, ValueError):
        raise ClassificationError("Invalid sanitized classification input") from None
    if task_hint is not None:
        return TaskClassification(task=task_hint, reason=ClassificationReason.USER_HINT)
    if spec.required_fields:
        return TaskClassification(
            task=TaskCategory.EXTRACT, reason=ClassificationReason.REQUIRED_FIELDS
        )
    if (
        spec.requires_json
        or spec.min_bullets is not None
        or spec.max_bullets is not None
        or spec.min_chars > 1
        or spec.max_chars < MAX_RESPONSE_CHARS
    ):
        return TaskClassification(
            task=TaskCategory.FORMAT, reason=ClassificationReason.SHAPE_CONSTRAINT
        )
    totals = score_tasks(payload.text)
    if spec.allowed_labels:
        totals[TaskCategory.CLASSIFY] = totals.get(TaskCategory.CLASSIFY, 0) + 3
    best = max(totals.values(), default=0)
    if best <= 0:
        return TaskClassification(task=TaskCategory.QA, reason=ClassificationReason.QA_FALLBACK)
    winner = next(task for task in _PRECEDENCE if totals.get(task, 0) == best)
    return TaskClassification(task=winner, reason=_REASONS[winner])
