"""Transcript cleanup for the published homily text.

Two layers, both fidelity-preserving: the homilist's words are the
product, so cleanup may repair how the words are presented but never
which words they are.

  1. Join repair (always on, deterministic, no model). Whisper
     segments stitched together keep their per-segment casing, so a
     segment that resumes mid-sentence keeps a capital letter
     ("...the highest perspective Looking at the world..."), and one
     that resumes a new sentence in lowercase keeps the lowercase.
     repair_segments() fixes exactly those seams - case at segment
     joins, protecting names and liturgical words that are correctly
     capitalized mid-sentence - plus spacing around punctuation.

  2. LLM polish (only when Ollama is enabled AND
     ENABLE_TRANSCRIPT_CLEANUP is on). A local model is asked to fix
     ONLY punctuation, capitalization, and sentence boundaries. Its
     output is not trusted: a fidelity gate compares the word stream
     before and after, and any polish that rewords, drops, or adds
     material is discarded in favour of the join-repaired text.

clean_paragraphs() is the single entry point - segments in,
(paragraphs, method) out, where method names what happened, for the
run log. The raw segments stay in the work folder
(homily_segments.json) either way, so nothing the pipeline publishes
is unrecoverable.
"""
from __future__ import annotations

import difflib
import re

from blog import BOOKS, paragraphs_from_segments
from config import Settings

# Words that are correctly capitalized mid-sentence in a homily, so a
# segment join must never lowercase them. A word wrongly KEPT
# capitalized is a typo; a name wrongly lowercased is a worse error,
# so this list errs on the generous side. Bible books come from
# blog.BOOKS so the two modules cannot drift apart.
KEEP_CAPITALIZED = {
    "I", "I'm", "I'll", "I've", "I'd",
    "God", "Jesus", "Christ", "Lord", "Holy", "Spirit", "Father", "Son",
    "Mary", "Joseph", "Amen", "Alleluia", "Hosanna",
    "Catholic", "Catholics", "Christian", "Christians", "Church",
    "Gospel", "Eucharist", "Communion", "Mass", "Scripture", "Bible",
    "Pope", "Saint", "St", "Sacraments", "Sacrament",
    "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
    "Saturday",
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
} | set(BOOKS)

_TERMINAL = re.compile(r"""[.!?…]["'”’)\]]*\s*$""")
_FIRST_WORD = re.compile(r"""^(\s*["'“‘(\[]?)([A-Za-z]+)""")
_SPACE_BEFORE_PUNCT = re.compile(r"\s+([,.;:!?…])")

POLISH_MIN_FIDELITY = 0.90


def repair_segments(segments: list[dict]) -> list[dict]:
    """Return copies of the segments with join casing repaired.

    A segment is a continuation when the previous segment does not
    end with terminal punctuation; a capitalized first word at such a
    join is lowered unless it is a name/liturgical word or an
    all-caps token (e.g. "II" in Vatican II). At a sentence boundary
    the mirror fix applies: a lowercase first word is capitalized."""
    out: list[dict] = []
    prev_terminal = True  # The transcript start is a sentence start.
    for seg in segments:
        text = " ".join((seg.get("text") or "").split())
        text = _SPACE_BEFORE_PUNCT.sub(r"\1", text)
        if text:
            m = _FIRST_WORD.match(text)
            if m:
                prefix, word = m.group(1), m.group(2)
                rest = text[m.end():]
                if prev_terminal and word[0].islower():
                    word = word[0].upper() + word[1:]
                elif (not prev_terminal and word[0].isupper()
                      and not word.isupper()
                      and word not in KEEP_CAPITALIZED):
                    word = word[0].lower() + word[1:]
                text = prefix + word + rest
            prev_terminal = bool(_TERMINAL.search(text))
        fixed = dict(seg)
        fixed["text"] = text
        out.append(fixed)
    return out


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def fidelity_ratio(raw: str, polished: str) -> float:
    """Word-stream similarity 0..1 (word ORDER matters). Punctuation,
    capitalization, and paragraphing changes leave this at ~1.0;
    rewording, dropping, or inventing material pulls it down."""
    a, b = _words(raw), _words(polished)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(a=a, b=b, autojunk=False).ratio()


def fidelity_ok(raw: str, polished: str,
                min_ratio: float = POLISH_MIN_FIDELITY) -> bool:
    """The polish gate: same words, in the same order, in the same
    amount (word count within +/-12% catches summarising and
    padding even when the shared words still align)."""
    if not polished.strip():
        return False
    a, b = len(_words(raw)), len(_words(polished))
    if a == 0 or not (0.88 <= b / a <= 1.12):
        return False
    return fidelity_ratio(raw, polished) >= min_ratio


_POLISH_PROMPT = (
    "You are a copyeditor preparing a Catholic homily transcript for "
    "publication. Fix ONLY punctuation, capitalization, and sentence "
    "boundaries, and keep the existing paragraph breaks (blank lines) "
    "where they are. Do NOT add, remove, replace, or reorder any "
    "words. Do NOT add headings, comments, or quotation marks around "
    "the text. Reply with ONLY the corrected transcript.\n\n"
)


def polish_paragraphs(settings: Settings,
                      paragraphs: list[str]) -> list[str] | None:
    """Ask the local LLM to polish the paragraphs. Returns None on
    any failure (server down, bad response) - cleanup must never be
    the reason a homily fails to publish."""
    try:
        import requests

        resp = requests.post(
            f"{settings.ollama_host}/api/generate",
            json={"model": settings.ollama_model,
                  "prompt": _POLISH_PROMPT + "\n\n".join(paragraphs),
                  "stream": False},
            timeout=600,
        )
        resp.raise_for_status()
        out = (resp.json().get("response") or "").strip()
        if not out:
            return None
        return [p.strip() for p in out.split("\n\n") if p.strip()]
    except Exception:
        return None


def clean_paragraphs(settings: Settings,
                     segments: list[dict]) -> tuple[list[str], str]:
    """Segments -> (published paragraphs, method) for one homily.

    Method is "join-repair" when only the deterministic layer ran
    (or the polish was unavailable/rejected - the reason is in the
    string, for the run log), "llm-polish" when the gated LLM output
    was accepted."""
    paragraphs = paragraphs_from_segments(repair_segments(segments))
    if not (settings.enable_ollama and settings.enable_transcript_cleanup):
        return paragraphs, "join-repair"
    polished = polish_paragraphs(settings, paragraphs)
    if polished is None:
        return paragraphs, "join-repair (polish unavailable)"
    raw_text = " ".join(paragraphs)
    polished_text = " ".join(polished)
    if fidelity_ok(raw_text, polished_text):
        return polished, "llm-polish"
    return paragraphs, (
        "join-repair (polish rejected: fidelity "
        f"{fidelity_ratio(raw_text, polished_text):.2f} "
        f"< {POLISH_MIN_FIDELITY})"
    )
