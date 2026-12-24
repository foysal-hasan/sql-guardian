"""The words of a text without endings and very common words, for the stand-in embeddings."""

import re

STOP = set(
    """a about after again all also am an and any are as at be because been before being but by can cannot could did
do does doing don each else ever every for from get gets getting go going got had has have having he hello help her
here hi him his how i if in into is isn it its just know let like ll me might more most my need no not now of off on
one only or other our out over please re really s same say says she should so some still such t than thank thanks that
the their them then there these they thing this those through to too try trying under until up us use used using ve very
want was way we well were what when where which while who why will with within would yes you your yours""".split()
)
WORD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def stem(word: str) -> str:
    for suffix, keep in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4 and not word.endswith("ss"):
            word = word[: -len(suffix)] + keep
            break
    return word[:-1] if word.endswith("e") and len(word) > 4 else word


def terms(text: str) -> list[str]:
    text = text.casefold().replace("\u2019", "'").replace("'", " ")
    return [stem(w) for w in WORD.findall(text) if len(w) > 1 and w not in STOP]
