import re
import unicodedata
from collections.abc import Sequence

from app.ai.dietary_words import (
    FORBIDDEN_WORDS,
    SAFE_BRACKET_NOTES,
    SAFE_PHRASES,
    SAFE_PREFIX_STOP_WORDS,
    SAFE_PREFIXES,
)
from app.shared.schemas import Diet, RecipeContent

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_WORD_PART = r"[a-z0-9]+(?:['’][a-z0-9]*)*"
_PLAIN_WORD = rf"{_WORD_PART}(?:-{_WORD_PART})*"
_PLAIN_FOOD_RE = re.compile(rf"^{_PLAIN_WORD}(?: +{_PLAIN_WORD})*$", re.IGNORECASE)
_PLAIN_FOOD_CHUNK_RE = re.compile(rf"{_PLAIN_WORD}(?: +{_PLAIN_WORD})*", re.IGNORECASE)
_TRAILING_BRACKET_RE = re.compile(r"^ *(.+?) *\(([^()]+)\) *$")


def _fold_ascii(text: str) -> str:
    """Decompose accents and drop combining marks."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_tokens(text: str) -> list[str]:
    """Lowercase, strip simple accents, and split into alphanumeric word tokens."""
    cleaned = _NON_ALNUM_RE.sub(" ", _fold_ascii(text).lower()).strip()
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


def _mask_phrases(tokens: list[str | None], phrases: Sequence[str]) -> None:
    tokenized = sorted(
        (normalize_tokens(phrase) for phrase in phrases),
        key=len,
        reverse=True,
    )
    for phrase in tokenized:
        if not phrase:
            continue
        while (idx := _find_phrase_index(tokens, phrase)) != -1:
            for offset in range(len(phrase)):
                tokens[idx + offset] = None


def _mask_safe_prefixes(tokens: list[str | None], diet: Diet) -> None:
    ordered = sorted(
        (
            (normalize_tokens(prefix), words)
            for prefix, diets, words in SAFE_PREFIXES
            if diet in diets
        ),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    for prefix, neutralized_words in ordered:
        if not prefix:
            continue
        while (idx := _find_phrase_index(tokens, prefix)) != -1:
            end = idx + len(prefix)
            for offset in range(idx, end):
                tokens[offset] = None
            span_end = end
            while span_end < len(tokens):
                current = tokens[span_end]
                if current is None or current in SAFE_PREFIX_STOP_WORDS:
                    break
                span_end += 1
            if span_end > end:
                food_span = tokens[end:span_end]
                _mask_phrases(food_span, neutralized_words)
                tokens[end:span_end] = food_span


def _bracket_note_words(note: str, diet: Diet) -> tuple[str, ...] | None:
    normalized = " ".join(normalize_tokens(note))
    if normalized not in SAFE_BRACKET_NOTES:
        return None
    for prefix, diets, words in SAFE_PREFIXES:
        if " ".join(normalize_tokens(prefix)) == normalized and diet in diets:
            return words
    return None


def _mask_trailing_bracket(folded_name: str, diet: Diet) -> list[str | None] | None:
    """Protect one plain-word food followed by a safe bracket note, or return None."""
    match = _TRAILING_BRACKET_RE.fullmatch(folded_name)
    if match is None:
        return None
    food_text, note_text = match.group(1), match.group(2)
    if _PLAIN_FOOD_RE.fullmatch(food_text) is None:
        return None
    neutralized = _bracket_note_words(note_text, diet)
    if neutralized is None:
        return None
    tokens = normalize_tokens(food_text)
    if any(token in SAFE_PREFIX_STOP_WORDS for token in tokens):
        return None
    masked: list[str | None] = list(tokens)
    _mask_phrases(masked, SAFE_PHRASES.get(diet, ()))
    _mask_safe_prefixes(masked, diet)
    _mask_phrases(masked, neutralized)
    return masked


def ingredient_violates_diet(ingredient_name: str, diet: Diet) -> bool:
    """Return True if an ingredient name contains a forbidden word for the given diet."""
    forbidden = FORBIDDEN_WORDS.get(diet)
    if not forbidden:
        return False

    folded = _fold_ascii(ingredient_name)
    masked = _mask_trailing_bracket(folded, diet)
    if masked is None:
        masked = []
        for chunk in _PLAIN_FOOD_CHUNK_RE.findall(folded):
            chunk_tokens: list[str | None] = list(normalize_tokens(chunk))
            _mask_phrases(chunk_tokens, SAFE_PHRASES.get(diet, ()))
            _mask_safe_prefixes(chunk_tokens, diet)
            masked.extend(chunk_tokens)
    if not any(token is not None for token in masked):
        return False

    for entry in forbidden:
        phrase = normalize_tokens(entry)
        if phrase and _find_phrase_index(masked, phrase) != -1:
            return True
    return False


def first_violated_diet(
    ingredient_names: Sequence[str],
    diets: Sequence[Diet],
) -> Diet | None:
    """Return the first requested diet violated by any ingredient name, or None."""
    for diet in diets:
        for name in ingredient_names:
            if ingredient_violates_diet(name, diet):
                return diet
    return None


def first_violated_recipe_diet(recipe: RecipeContent, diets: Sequence[Diet]) -> Diet | None:
    """Return the first requested diet violated by a recipe's ingredient names, or None."""
    return first_violated_diet([ing.name for ing in recipe.ingredients], diets)


def ingredients_pass_dietary_check(
    ingredient_names: Sequence[str],
    diets: Sequence[Diet],
) -> bool:
    """Check ingredient names against all requested dietary preferences (REC-04, PLAN-10)."""
    return first_violated_diet(ingredient_names, diets) is None


def recipe_passes_dietary_check(recipe: RecipeContent, diets: Sequence[Diet]) -> bool:
    """Check only ingredient names against all requested dietary preferences (REC-04)."""
    return first_violated_recipe_diet(recipe, diets) is None
