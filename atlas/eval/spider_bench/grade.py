"""Shared answer check: a numeric truth must equal a number in the answer; a text truth must appear in it."""
import re


def norm(s) -> str:
    return " ".join(str(s or "").lower().replace("’", "'").replace("‘", "'").split())


def matches(answer, truths) -> bool:
    a = norm(answer)
    nums = {float(x) for x in re.findall(r"\d+(?:\.\d+)?", a.replace(",", ""))}
    for t in truths:
        if re.fullmatch(r"\d+(?:\.\d+)?", t):
            if float(t) in nums:
                return True
        elif norm(t) in a:
            return True
    return False
