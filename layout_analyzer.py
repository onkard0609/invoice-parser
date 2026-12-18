import re


def cluster_lines_by_y(chars: list[dict], y_tolerance: float = 3.5) -> list[list[dict]]:
    if not chars:
        return []
    sorted_chars = sorted(chars, key=lambda c: (round(c.get("top", 0) / y_tolerance), c.get("x0", 0)))
    lines = []
    current_line = [sorted_chars[0]]
    prev_top = sorted_chars[0].get("top", 0)

    for ch in sorted_chars[1:]:
        if abs(ch.get("top", 0) - prev_top) <= y_tolerance:
            current_line.append(ch)
        else:
            lines.append(sorted(current_line, key=lambda c: c.get("x0", 0)))
            current_line = [ch]
            prev_top = ch.get("top", 0)

    if current_line:
        lines.append(sorted(current_line, key=lambda c: c.get("x0", 0)))
    return lines


def _chars_to_text(line_chars: list[dict], space_threshold: float = 3.0) -> str:
    if not line_chars:
        return ""
    parts = [line_chars[0].get("text", "")]
    for i in range(1, len(line_chars)):
        prev_c = line_chars[i - 1]
        curr_c = line_chars[i]
        gap = curr_c.get("x0", 0) - prev_c.get("x1", curr_c.get("x0", 0))
        if gap > space_threshold:
            parts.append(" ")
        parts.append(curr_c.get("text", ""))
    return "".join(parts).strip()


def split_blocks(clustered_lines: list[list[dict]], vertical_gap: float = 14.0) -> list[list[str]]:
    if not clustered_lines:
        return []

    blocks = []
    current_block = []
    prev_bottom = None

    for line_chars in clustered_lines:
        text = _chars_to_text(line_chars)
        if not text:
            continue
        top = min(c.get("top", 0) for c in line_chars)
        bottom = max(c.get("bottom", top) for c in line_chars)

        if prev_bottom is not None and (top - prev_bottom) > vertical_gap and current_block:
            blocks.append(current_block)
            current_block = [text]
        else:
            current_block.append(text)
        prev_bottom = bottom

    if current_block:
        blocks.append(current_block)
    return blocks


def detect_table_from_block(block: list[str]) -> list[list[str]] | None:
    if not block or len(block) < 2:
        return None
    rows = []
    for line in block:
        cols = [c.strip() for c in re.split(r"\s{2,}|\t|\|", line) if c.strip()]
        if len(cols) >= 2:
            rows.append(cols)
    return rows if len(rows) >= 2 else None
