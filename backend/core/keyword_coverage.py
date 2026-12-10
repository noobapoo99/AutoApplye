"""
Keyword coverage: how many of a job's key skills and terms a resume mentions.

This is what keyword tailoring changes, so it is measured before and after and
used to decide whether a job needs review. (The embedding "match" compares the
whole documents' meaning, which a few keyword swaps barely move.)

Matching is deliberately forgiving, but only about wording, never about skills:
- "JavaScript/React" is covered if either part is mentioned;
- generic words are ignored ("Full-stack development" ~ "Full Stack");
- plurals match ("Code reviews" ~ "code review");
- a few standard short forms count ("DSA" for data structures/algorithms).
"""
from __future__ import annotations

import re
from typing import Any

MAX_KEYWORDS = 25

# Words that describe a skill rather than name it.
_GENERIC = {
    "development", "developer", "programming", "practices", "practice", "skills", "skill",
    "experience", "knowledge", "collaboration", "and", "with", "of", "in", "the", "for",
}
# Standard short forms: a keyword word -> forms that also count for it.
_ALIASES = {
    "data": {"dsa"}, "structures": {"dsa"}, "algorithms": {"dsa"},
    "javascript": {"js"}, "typescript": {"ts"}, "kubernetes": {"k8s"},
    "postgresql": {"postgres"}, "golang": {"go"},
    "ai": {"artificial intelligence", "llm", "llms", "genai"},
    "ml": {"machine learning"},
    "machine": {"ml"}, "learning": {"ml"},
    "oop": {"oops"}, "oops": {"oop"},
}
# Words that alone don't name a skill ("frameworks", "scalable"): a keyword
# made only of these (and generic words) is dropped from a job's list.
_VAGUE = {
    "framework", "tool", "technology", "technologie", "language", "platform", "system",
    "solution", "application", "production", "deployment", "scalable", "maintainable",
    "reliable", "robust", "quality", "code", "software", "engineering", "industry",
    "aligned", "modern", "best", "high", "performance",
}
_HYPHENS = re.compile(r"[‐-―−]")
_TOKEN = re.compile(r"[a-z0-9][a-z0-9+#.]*")


def _norm(text: str) -> str:
    return _HYPHENS.sub("-", text.lower())


def _stem(word: str) -> str:
    word = word.rstrip(".")
    if "." in word:  # a name like node.js or asp.net: never strip its letters
        return word
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


# Keyed by the stemmed word, as keywords are compared stemmed.
_ALIASES = {_stem(word): forms for word, forms in _ALIASES.items()}


def _tokens(text: str) -> set[str]:
    tokens = set()
    # "back-end" also counts as "backend".
    tokens.update(_stem(a + b) for a, b in re.findall(r"\b([a-z]+)-([a-z]+)\b", _norm(text)))
    for token in _TOKEN.findall(_norm(text).replace("-", " ")):
        token = _stem(token)
        tokens.add(token)
        if "." in token:  # "React.js" also counts as "React"
            tokens.add(token.split(".", 1)[0])
    return tokens


def _part_covered(part: str, tokens: set[str], text: str) -> bool:
    words = [_stem(w) for w in _TOKEN.findall(_norm(part).replace("-", " "))]
    needed = [w for w in words if w not in _GENERIC] or words
    if not needed:
        return False
    for word in needed:
        if word in tokens:
            continue
        if any(
            (alias in text) if " " in alias else (_stem(alias) in tokens)
            for alias in _ALIASES.get(word, ())
        ):
            continue
        return False
    return True


def is_covered(keyword: str, resume_text: str) -> bool:
    """Does the resume mention this keyword (or one of its "/" alternatives)?"""
    text = _norm(resume_text)
    tokens = _tokens(resume_text)
    parts = [p for p in re.split(r"[/|]|\bor\b", keyword) if p.strip()]
    return any(_part_covered(part, tokens, text) for part in parts)


def job_keywords(*sources: Any) -> list[str]:
    """The job's keywords, deduplicated, from the first source that has any."""
    for source in sources:
        if not source:
            continue
        items = source if isinstance(source, (list, tuple)) else re.split(r"[,\n]", str(source))
        seen: set[str] = set()
        keywords = []
        for item in items:
            keyword = str(item).strip()
            if keyword and keyword.lower() not in seen:
                seen.add(keyword.lower())
                keywords.append(keyword)
        if keywords:
            return keywords[:MAX_KEYWORDS]
    return []


def _first_position(keyword: str, text: str) -> int:
    """Where the job text first mentions the keyword (for a stable order)."""
    positions = []
    for part in re.split(r"[/|]|\bor\b", keyword):
        words = _TOKEN.findall(_norm(part).replace("-", " "))
        needed = [w for w in words if _stem(w) not in _GENERIC] or words
        if needed:
            match = re.search(r"(?<![a-z0-9])" + re.escape(needed[0].rstrip(".")), text)
            if match:
                positions.append(match.start())
    return min(positions) if positions else len(text)


def _is_vague(keyword: str) -> bool:
    words = {_stem(w) for w in _TOKEN.findall(_norm(keyword).replace("-", " "))}
    return words <= (_VAGUE | _GENERIC | {"programming"})


def ground_keywords(candidates: Any, jd_text: str, limit: int = MAX_KEYWORDS) -> list[str]:
    """
    The candidates the job text actually names, deduplicated, in the order the
    job text first mentions them. The same candidates and text always give the
    same list, and a keyword the posting doesn't name can't sneak in.
    """
    text = _norm(jd_text or "")
    kept = [
        k for k in job_keywords(candidates)[:100]
        if not _is_vague(k) and is_covered(k, jd_text or "")
    ]
    order = {k: (_first_position(k, text), i) for i, k in enumerate(kept)}
    return sorted(kept, key=order.__getitem__)[:limit]


def pinned_keywords(stored: Any, jd_text: str, min_keywords: int = 3) -> list[str] | None:
    """
    The keywords already stored for this job, if they still describe it: at
    least ``min_keywords`` of them, and at least 80% still named in the job
    text. Otherwise None (extract afresh). Lists made before keywords were
    grounded in the posting usually fail this, and are replaced once.
    """
    stored_list = job_keywords(stored)
    if not stored_list:
        return None
    still_named = [k for k in stored_list if is_covered(k, jd_text or "")]
    if len(still_named) < min_keywords or len(still_named) < 0.8 * len(stored_list):
        return None
    return still_named


def coverage(keywords: list[str], resume_text: str) -> dict[str, Any]:
    """{"covered", "missing", "total", "ratio"} for a resume against the job's keywords."""
    covered = [k for k in keywords if is_covered(k, resume_text)]
    missing = [k for k in keywords if k not in covered]
    total = len(keywords)
    return {
        "covered": covered,
        "missing": missing,
        "total": total,
        "ratio": round(len(covered) / total, 3) if total else None,
    }


__all__ = [
    "MAX_KEYWORDS", "coverage", "ground_keywords", "is_covered", "job_keywords", "pinned_keywords",
]
