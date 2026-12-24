"""Text that Postgres can store."""

from typing import Annotated

from pydantic import AfterValidator


def no_null_bytes(text: str) -> str:
    if "\x00" in text:
        raise ValueError("Text cannot contain null bytes")
    return text


Text = Annotated[str, AfterValidator(no_null_bytes)]
