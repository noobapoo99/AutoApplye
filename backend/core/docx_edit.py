"""
Edit Word paragraphs without losing their formatting.

python-docx's ``paragraph.text = ...`` deletes every run (bold, italic, fonts,
links) and writes one plain run. Resumes put formatting inside a line (bold
keywords, linked text), so tailoring must change only the characters that
differ and leave everything else exactly as it was.
"""
from __future__ import annotations

import copy
from difflib import SequenceMatcher
from typing import Any

from docx.text.hyperlink import Hyperlink
from docx.text.run import Run


def _runs(paragraph: Any) -> list[Run]:
    """Every run in reading order, including runs inside hyperlinks."""
    runs: list[Run] = []
    for item in paragraph.iter_inner_content():
        if isinstance(item, Run):
            runs.append(item)
        elif isinstance(item, Hyperlink):
            runs.extend(item.runs)
    return runs


def set_text_keep_format(paragraph: Any, new_text: str) -> None:
    """
    Make the paragraph read ``new_text`` while keeping each character's
    formatting. Unchanged text keeps its run; inserted text takes the formatting
    of the text it replaces (or of the text right before it).
    """
    runs = _runs(paragraph)
    texts = [run.text for run in runs]
    old_text = "".join(texts)
    if old_text == new_text:
        return
    if not runs:
        paragraph.add_run(new_text)
        return

    matcher = SequenceMatcher(None, old_text, new_text, autojunk=False)
    # Apply edits from the end so earlier offsets stay valid.
    for tag, i1, i2, j1, j2 in reversed(matcher.get_opcodes()):
        if tag == "equal":
            continue
        insert = new_text[j1:j2]
        # Locate run boundaries for the current texts.
        starts, pos = [], 0
        for text in texts:
            starts.append(pos)
            pos += len(text)
        # Delete old_text[i1:i2] across the runs it spans.
        for k, text in enumerate(texts):
            start, end = starts[k], starts[k] + len(text)
            lo, hi = max(i1, start), min(i2, end)
            if lo < hi:
                texts[k] = text[: lo - start] + text[hi - start:]
        # Insert into the run that held the first replaced character; for a pure
        # insertion, into the run that ends at the insertion point.
        if insert:
            # Last run starting at or before i1 (starts are from before the delete,
            # which only removed text at or after i1, so offsets still hold).
            target = max(k for k in range(len(starts)) if starts[k] <= i1)
            if tag == "insert" and target > 0 and starts[target] == i1:
                target -= 1  # extend the previous run rather than prepend to the next
            offset = max(0, min(i1 - starts[target], len(texts[target])))
            texts[target] = texts[target][:offset] + insert + texts[target][offset:]

    for run, text in zip(runs, texts, strict=True):
        if run.text != text:
            run.text = text


def keep_right_aligned_part(old_text: str, new_text: str) -> str:
    """
    Lines like "Engineer - Acme<TAB>Jan 2026 - Present" right-align the date with a
    tab. If an edit turned the tab into a space but kept the date, put the tab back
    so the date stays right-aligned.
    """
    if "\t" not in old_text or "\t" in new_text:
        return new_text
    right = old_text.split("\t", 1)[1].strip()
    stripped = new_text.rstrip()
    if right and stripped.endswith(right):
        return stripped[: -len(right)].rstrip() + "\t" + old_text.split("\t", 1)[1]
    return new_text


def clone_paragraph_after(paragraph: Any, text: str) -> Any:
    """Insert a copy of ``paragraph`` (same style and run formatting) after it, reading ``text``."""
    from docx.text.paragraph import Paragraph

    new_p = copy.deepcopy(paragraph._p)
    paragraph._p.addnext(new_p)
    clone = Paragraph(new_p, paragraph._parent)
    runs = _runs(clone)
    if runs:
        runs[0].text = text
        for run in runs[1:]:
            run.text = ""
    else:
        clone.add_run(text)
    return clone


__all__ = ["clone_paragraph_after", "keep_right_aligned_part", "set_text_keep_format"]
