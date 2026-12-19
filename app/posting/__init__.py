"""One posting, written from the description, guarded, and marked as a draft."""
from .generator import Posting, build_posting, unsupported_sentences, write_posting
from .platforms import Platform, recommend, recommend_all

__all__ = ["Posting", "build_posting", "unsupported_sentences", "write_posting",
           "Platform", "recommend", "recommend_all"]
