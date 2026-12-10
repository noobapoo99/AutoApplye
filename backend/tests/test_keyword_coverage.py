"""Keyword coverage: forgiving about wording, strict about skills, and it decides flagging."""
import pytest

from core.keyword_coverage import coverage, is_covered, job_keywords

RESUME = (
    "Skills\nLanguages: C++, Python, JavaScript\nFrameworks: React.js, Next.js, Node.js\n"
    "Others: DSA, OOPS, Back-end services, Full Stack apps\n"
    "Experience\n• Led code review for the team and wrote tests"
)


@pytest.mark.parametrize("keyword", [
    "Python", "React", "Node.js", "JavaScript/React", "Full-stack development",
    "Backend development", "Code reviews", "Data Structures", "Algorithms", "OOP", "c++",
])
def test_wording_variants_count(keyword):
    assert is_covered(keyword, RESUME)


@pytest.mark.parametrize("keyword", ["Go", "Java", "Kubernetes", "Unit testing", "Secure coding practices"])
def test_skills_not_on_the_resume_do_not(keyword):
    assert not is_covered(keyword, RESUME)


def test_unicode_hyphens_and_dedupe():
    assert is_covered("Full‑stack", RESUME)
    assert job_keywords(["Python", "python", " ", "Go"]) == ["Python", "Go"]
    assert job_keywords(None, "Python, Go") == ["Python", "Go"]


def test_coverage_counts():
    c = coverage(["Python", "Go", "React", "Kubernetes"], RESUME)
    assert c["covered"] == ["Python", "React"] and c["missing"] == ["Go", "Kubernetes"]
    assert c["total"] == 4 and c["ratio"] == 0.5
    assert coverage([], RESUME)["ratio"] is None


def _agent():
    from agents.resume_agent import ResumeEditorAgent
    return ResumeEditorAgent.__new__(ResumeEditorAgent)


def test_flags_on_low_coverage_even_with_a_good_match():
    low = coverage(["Go", "Java", "Kubernetes", "Python"], RESUME)
    flagged, reason = _agent()._review_decision(low, match_score_after=0.9)
    assert flagged and reason.startswith("Covers 1 of 4 job keywords (25%), below 50%. Missing: Go, Java")


def test_good_coverage_is_not_flagged_even_with_a_low_match():
    good = coverage(["Python", "React", "Node.js", "Go"], RESUME)
    assert _agent()._review_decision(good, match_score_after=0.01) == (False, None)


def test_few_keywords_fall_back_to_the_match_score():
    few = coverage(["Go"], RESUME)
    flagged, reason = _agent()._review_decision(few, match_score_after=0.01)
    assert flagged and reason.startswith("Match score")


def test_summary_shows_keywords_before_and_after():
    from agents.resume_agent import ResumeEditorAgent

    class Tracker:
        def succeed(self, message, **kw):
            self.message = message

    tracker = Tracker()
    ResumeEditorAgent.__new__(ResumeEditorAgent).summarize({
        "match_score_before": 0.69, "match_score_after": 0.69, "strategy_used": "keyword_injection",
        "sections_changed": ["skills"],
        "keyword_coverage_before": {"covered": ["a"], "total": 4},
        "keyword_coverage_after": {"covered": ["a", "b"], "total": 4},
    }, tracker)
    assert "keywords 1/4 → 2/4, match 0.69 → 0.69" in tracker.message
