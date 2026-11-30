from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class SearchJobsRequest(BaseModel):
    query: str = Field(min_length=1, max_length=200)
    # How many listings to show. Cheap now: nothing is scraped until you pick.
    max_jobs: int = Field(10, ge=1, le=50)
    # Where to look, e.g. "Bengaluru, India" or "Remote". Empty = Google's guess.
    location: str | None = Field(None, max_length=100)
    # Keep postings whose minimum experience requirement is in this range
    # (years, inclusive). Postings that don't state one are always kept.
    min_experience: int | None = Field(None, ge=0, le=30)
    max_experience: int | None = Field(None, ge=0, le=30)
    # Deprecated: the resume strategy is chosen when starting jobs
    # (POST /api/jobs/results/start). Accepted for older clients, ignored.
    strategy: str | None = None

    @field_validator("query")
    @classmethod
    def _strip_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query must not be blank")
        return value

    @model_validator(mode="after")
    def _check_experience_range(self) -> "SearchJobsRequest":
        if (
            self.min_experience is not None
            and self.max_experience is not None
            and self.min_experience > self.max_experience
        ):
            raise ValueError("min_experience must not be greater than max_experience")
        return self

    @field_validator("location")
    @classmethod
    def _clean_location(cls, value: str | None) -> str | None:
        value = (value or "").strip()
        return value or None


class SearchResultsRequest(BaseModel):
    """Act on some listings of one search."""

    run_id: str
    result_ids: list[str] = Field(min_length=1, max_length=100)


class StartResultsRequest(SearchResultsRequest):
    # Resume edit strategy for these jobs (see GET /api/jobs/strategies).
    strategy: str | None = None


class ReviewDecisionRequest(BaseModel):
    job_id: str
    decision: Literal["proceed", "skip"]


class UserDataRequest(BaseModel):
    full_name: str
    first_name: str
    last_name: str
    email: str
    phone: str
    linkedin_url: str
    github_url: str | None = None
