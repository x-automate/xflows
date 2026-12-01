"""Knowledge base chunking and ranking (XP-6).

Stdlib only, deterministic, no embedding service: documents are split into
paragraph-packed chunks at upload, and a query is ranked against a
collection's chunks with BM25 at search time. Good for persona knowledge
bases of tens to a few hundred documents; embedding retrieval is a follow-up.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Iterable

CHUNK_CHARS = 800
BM25_K1 = 1.5
BM25_B = 0.75

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_PARAGRAPH_RE = re.compile(r"\n\s*\n")
_SENTENCE_RE = re.compile(r"(?<=[.!?؟])\s+")
STOPWORDS = frozenset(
    "a an and are as at be been by can could did do does for from had has have how i in is it its "
    "me my of on or our so than that the their them then there these they this those to was we "
    "were what when where which who why will with would you your".split()
    # Common Arabic function words, in normalised form (see _normalize_arabic).
    + "في من علي الي عن ان او ثم مع هذا هذه ذلك تلك التي الذي كل اي ما لا هو هي قد".split()
)

_ARABIC_LETTER_RE = re.compile(r"[\u0621-\u064a]")
# Harakat, Quranic marks, superscript alef and tatweel: they split \w+ words.
_ARABIC_MARKS_RE = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
_ARABIC_LETTER_FORMS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه"})
_ARABIC_ARTICLES = ("وال", "بال", "كال", "فال", "لل", "ال")


def _normalize_arabic(token: str) -> str:
    """One form per Arabic word: unified alef/yaa/taa marbuta, definite article dropped."""
    token = token.translate(_ARABIC_LETTER_FORMS)
    for article in _ARABIC_ARTICLES:
        if token.startswith(article) and len(token) - len(article) >= 2:
            return token[len(article):]
    return token


def tokenize(text: str) -> list[str]:
    """Lower-case unicode words, stopwords dropped; English plural -s folded,
    Arabic normalised (diacritics, letter forms, definite article)."""
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(_ARABIC_MARKS_RE.sub("", text.lower())):
        if _ARABIC_LETTER_RE.search(raw):
            raw = _normalize_arabic(raw)
        elif len(raw) > 3 and raw.endswith("s") and not raw.endswith("ss"):
            raw = raw[:-1]
        if raw in STOPWORDS:
            continue
        tokens.append(raw)
    return tokens


def _is_heading(paragraph: str) -> bool:
    return all(line.lstrip().startswith("#") for line in paragraph.splitlines() if line.strip())


def chunk_text(text: str, max_chars: int = CHUNK_CHARS) -> list[str]:
    """Pack paragraphs into passages of at most ``max_chars``; split longer ones.

    Markdown headings stay with the paragraph that follows them, a passage
    breaks at a section heading once it is half full, and a passage that
    continues a section starts with that section's heading for context.
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    pieces: list[str] = []
    pending_heading = ""
    last_heading = ""
    for paragraph in _PARAGRAPH_RE.split(normalized):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if _is_heading(paragraph):
            pending_heading = f"{pending_heading}\n\n{paragraph}" if pending_heading else paragraph
            last_heading = paragraph.splitlines()[-1].strip()
            continue
        if pending_heading:
            paragraph = f"{pending_heading}\n\n{paragraph}"
            pending_heading = ""
        if len(paragraph) <= max_chars:
            pieces.append(paragraph)
        else:
            # Leave room to repeat the section heading on each continuation.
            budget = max(max_chars // 2, max_chars - len(last_heading) - 2) if last_heading else max_chars
            pieces.extend(_split_long(paragraph, budget))
    if pending_heading:
        pieces.append(pending_heading)

    chunks: list[str] = []
    current = ""
    section = ""
    for piece in pieces:
        heading_lines = [line.strip() for line in piece.splitlines() if line.lstrip().startswith("#")]
        starts_section = piece.lstrip().startswith("#")
        if current and (
            len(current) + 2 + len(piece) > max_chars or (starts_section and len(current) >= max_chars // 2)
        ):
            chunks.append(current)
            current = ""
            if not starts_section and section and len(section) + 2 + len(piece) <= max_chars:
                current = section
        current = f"{current}\n\n{piece}" if current else piece
        if heading_lines:
            section = heading_lines[-1]
    if current:
        chunks.append(current)
    return chunks


def _split_long(paragraph: str, max_chars: int) -> list[str]:
    out: list[str] = []
    current = ""
    for sentence in _SENTENCE_RE.split(paragraph):
        while len(sentence) > max_chars:
            cut = sentence.rfind(" ", 0, max_chars)
            cut = cut if cut > max_chars // 2 else max_chars
            if current:
                out.append(current)
                current = ""
            out.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > max_chars:
            out.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}" if current else sentence
    if current:
        out.append(current)
    return out


def rank_chunks(
    chunks: Iterable[dict[str, Any]],
    query: str,
    *,
    top_k: int = 4,
    min_score: float = 0.0,
) -> list[dict[str, Any]]:
    """BM25-rank chunk dicts (each with a ``text`` key) against ``query``.

    Returns copies of the matching chunks with a ``score``, best first; ties
    break on document name then chunk index so results are stable.
    """
    chunk_list = list(chunks)
    query_terms = set(tokenize(query))
    if not query_terms or not chunk_list:
        return []
    documents = [tokenize(str(chunk.get("text", ""))) for chunk in chunk_list]
    total = len(documents)
    average_length = (sum(len(doc) for doc in documents) / total) or 1.0
    document_frequency: Counter[str] = Counter()
    for doc in documents:
        document_frequency.update(set(doc))

    results: list[dict[str, Any]] = []
    for chunk, terms in zip(chunk_list, documents):
        frequencies = Counter(terms)
        length = len(terms) or 1
        score = 0.0
        for term in query_terms:
            frequency = frequencies.get(term)
            if not frequency:
                continue
            df = document_frequency[term]
            idf = math.log(1 + (total - df + 0.5) / (df + 0.5))
            score += idf * frequency * (BM25_K1 + 1) / (
                frequency + BM25_K1 * (1 - BM25_B + BM25_B * length / average_length)
            )
        if score > min_score:
            results.append({**chunk, "score": round(score, 4)})
    results.sort(key=lambda item: (-item["score"], str(item.get("docName", "")), int(item.get("chunkIndex", 0))))
    return results[: max(1, top_k)]


def format_passages(results: list[dict[str, Any]]) -> str:
    """Render ranked passages as cited text for a prompt."""
    blocks = []
    for index, result in enumerate(results, start=1):
        name = result.get("docName") or result.get("docId") or "document"
        blocks.append(f"[{index}] {name} (passage {int(result.get('chunkIndex', 0)) + 1})\n{result.get('text', '')}")
    return "\n\n".join(blocks)
