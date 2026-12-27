import re
import unicodedata
from collections.abc import Sequence

from app.ai.dietary_words import FORBIDDEN_WORDS, SAFE_PHRASES
from app.shared.schemas import Diet, RecipeContent

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def normalize_tokens(text: str) -> list[str]:
    """Lowercase, strip simple accents, and split into alphanumeric word tokens."""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = _NON_ALNUM_RE.sub(" ", ascii_folded.lower()).strip()
    return cleaned.split() if cleaned else []


def word_forms(word: str) -> set[str]:
    """Return a word and its simple singular forms for forgiving comparison."""
    forms = {word}
    if len(word) > 3 and word.endswith("ies"):
        forms.add(word[:-3] + "y")
    if len(word) > 3 and word.endswith("es"):
        forms.add(word[:-2])
    if len(word) > 2 and word.endswith("s") and not word.endswith("ss"):
        forms.add(word[:-1])
    return forms


def _words_match(left: str, right: str) -> bool:
    return bool(word_forms(left) & word_forms(right))


def _find_phrase_index(tokens: Sequence[str | None], phrase: Sequence[str]) -> int:
    span = len(phrase)
    if span == 0 or span > len(tokens):
        return -1
    for start in range(len(tokens) - span + 1):
        matched = True
        for offset, expected in enumerate(phrase):
            current = tokens[start + offset]
            if current is None or not _words_match(current, expected):
                matched = False
                break
        if matched:
            return start
    return -1


def tokens_contain_phrase(tokens: Sequence[str], phrase: Sequence[str]) -> bool:
    """Check whether phrase appears as contiguous whole words in tokens."""
    return _find_phrase_index(tokens, phrase) != -1


def _mask_safe_phrases(tokens: list[str], safe_phrases: Sequence[str]) -> list[str | None]:
    masked: list[str | None] = list(tokens)
    tokenized = sorted(
        (normalize_tokens(phrase) for phrase in safe_phrases),
        key=len,
        reverse=True,
    )
    for phrase in tokenized:
        if not phrase:
            continue
        while (idx := _find_phrase_index(masked, phrase)) != -1:
            for offset in range(len(phrase)):
                masked[idx + offset] = None
    return masked


def ingredient_violates_diet(ingredient_name: str, diet: Diet) -> bool:
    """Return True if an ingredient name contains a forbidden word for the given diet."""
    forbidden = FORBIDDEN_WORDS.get(diet)
    if not forbidden:
        return False

    tokens = normalize_tokens(ingredient_name)
    if not tokens:
        return False

    masked = _mask_safe_phrases(tokens, SAFE_PHRASES.get(diet, ()))
    for entry in forbidden:
        phrase = normalize_tokens(entry)
        if phrase and _find_phrase_index(masked, phrase) != -1:
            return True
    return False


def recipe_passes_dietary_check(recipe: RecipeContent, diets: Sequence[Diet]) -> bool:
    """Check only ingredient names against all requested dietary preferences (REC-04)."""
    for diet in diets:
        for ingredient in recipe.ingredients:
            if ingredient_violates_diet(ingredient.name, diet):
                return False
    return True
