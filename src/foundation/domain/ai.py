"""What a model call costs. Prices are US dollars per million tokens, checked 2026-12-10."""

from __future__ import annotations

import math
from dataclasses import dataclass

CACHE_WRITE = 1.25
IMAGE_TOKENS = 5_000  # More than any model uses for one image: larger images are shrunk to at most 4,784 tokens.


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float


PRICES = {
    "claude-opus-5-6": Price(4, 20, 0.20),
    "claude-sonnet-5-6": Price(2, 10, 0.10),
}
# Models that can take over after a safety decline may cost more, so unknown models are priced high.
UNKNOWN = Price(5, 25, 0.50)


@dataclass(frozen=True)
class Usage:
    model: str
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0

    @property
    def cost_micros(self) -> int:
        price = PRICES.get(self.model, UNKNOWN)
        return math.ceil(
            self.input_tokens * price.input
            + self.output_tokens * price.output
            + self.cache_write_tokens * price.input * CACHE_WRITE
            + self.cache_read_tokens * price.cache_read
        )


@dataclass(frozen=True)
class Image:
    """A PNG, JPEG, GIF or WebP file."""

    media_type: str
    data: bytes


def most_input_tokens(prompt_characters: int, images: int = 0) -> int:
    """Upper estimate: at least one token per two characters."""
    return math.ceil(prompt_characters / 2) + images * IMAGE_TOKENS


def worst_case_micros(model: str, prompt_characters: int, max_tokens: int, images: int = 0) -> int:
    """Upper estimate used to reserve budget before a call."""
    price = PRICES.get(model, UNKNOWN)
    tokens = most_input_tokens(prompt_characters, images)
    return math.ceil(tokens * price.input * CACHE_WRITE + max_tokens * price.output)
