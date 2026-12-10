"""Literal retrieval windows within one indexed source. Never join unrelated records."""

import re

from app.preprocessing.tokens import tokenizer


def evidence_units(text: str) -> list[tuple[int, int]]:
    """Locate sentences, fenced blocks and consecutive table rows without rewriting text."""
    units: list[tuple[int, int]] = []
    pos = 0
    block_start = None
    fence = ""
    table_start = None
    for line in text.splitlines(keepends=True):
        start, pos = pos, pos + len(line)
        trimmed = line.strip()
        if block_start is not None:
            if re.fullmatch(re.escape(fence[0]) + "{" + str(len(fence)) + ",}", trimmed):
                units.append((block_start, pos))
                block_start = None
            continue
        if table_start is not None and trimmed.count("|") < 2:
            units.append((table_start, start))
            table_start = None
        opening = re.match(r"^(`{3,}|~{3,})", trimmed)
        if opening:
            block_start, fence = start, opening[1]
        elif trimmed.count("|") >= 2:
            if table_start is None:
                table_start = start
        elif trimmed:
            stops = [start + m.end() for m in re.finditer(r"(?<=[.!?])\s+(?=[A-Z])", line)]
            units.extend(zip([start, *stops], [*stops, pos], strict=True))
    if block_start is not None:
        units.append((block_start, pos))
    if table_start is not None:
        units.append((table_start, pos))
    return units


def section_windows(text: str, token_target: int) -> list[str]:
    """Pack complete units to approximately token_target; oversized blocks stay intact."""
    windows: list[str] = []
    first, last, size = 0, 0, 0
    for start, end in evidence_units(text):
        unit = text[start:end]
        encoding = tokenizer().encode(unit, add_special_tokens=False)
        tokens = len(encoding.ids)
        if tokens > token_target and not re.search(
            r"[`~|\\\n]|(?:^|\s)--?[A-Za-z]|^\s*[$>]|\w:\s", unit.strip()
        ):
            if size:
                windows.append(text[first:last].strip())
                size = 0
            begin = 0
            for n in range(token_target, tokens, token_target):
                cut = encoding.offsets[n][0]
                while cut > begin and not unit[cut - 1].isspace():
                    cut -= 1
                if cut > begin:
                    windows.append(unit[begin:cut].strip())
                    begin = cut
            if unit[begin:].strip():
                windows.append(unit[begin:].strip())
            continue
        if size and size + tokens > token_target:
            windows.append(text[first:last].strip())
            size = 0
        if not size:
            first = start
        size += tokens
        last = end
    if size:
        windows.append(text[first:last].strip())
    return windows


def expanded_window(windows: list[str], index: int, char_budget: int) -> str:
    first = last = index
    remaining = char_budget - len(windows[index])
    for neighbor in (index - 1, index + 1):
        if 0 <= neighbor < len(windows) and len(windows[neighbor]) + 1 <= remaining:
            first, last = min(first, neighbor), max(last, neighbor)
            remaining -= len(windows[neighbor]) + 1
    return "\n".join(windows[first : last + 1])
