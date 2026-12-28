#!/usr/bin/env python3
from pathlib import Path
from xml.parsers import expat
from xml.sax.saxutils import quoteattr

DIRECTORY = Path("work")
WEEKDAYS = {
    "montag",
    "dinstag",
    "dienstag",
    "mittwoch",
    "donnerstag",
    "freitag",
    "samstag",
    "sonntag",
}

def _local_name(name):
    return name.rsplit("}", 1)[-1]


def _tag_end(raw, start):
    quote = None
    for index in range(start, len(raw)):
        byte = raw[index]
        if quote is not None:
            if byte == quote:
                quote = None
        elif byte in (ord('"'), ord("'")):
            quote = byte
        elif byte == ord(">"):
            return index + 1
    raise ValueError("Unclosed XML tag")


def _parse_xml(raw):
    parser = expat.ParserCreate(namespace_separator="}")
    stack = []
    roots = []

    def start_element(name, attrs):
        start = parser.CurrentByteIndex
        open_end = _tag_end(raw, start)
        node = {
            "name": name,
            "attrs": attrs,
            "start": start,
            "open_end": open_end,
            "end": None,
            "empty": raw[start:open_end].rstrip().endswith(b"/>"),
            "children": [],
            "text": [],
        }
        if stack:
            stack[-1]["children"].append(node)
        else:
            roots.append(node)
        stack.append(node)

    def end_element(_name):
        node = stack.pop()
        if node["empty"]:
            node["end"] = node["open_end"]
        else:
            node["end"] = _tag_end(raw, parser.CurrentByteIndex)

    def character_data(text):
        for node in stack:
            node["text"].append(text)

    parser.StartElementHandler = start_element
    parser.EndElementHandler = end_element
    parser.CharacterDataHandler = character_data
    parser.Parse(raw, True)
    return roots[0] if roots else None


def _find_descendant(node, name):
    if _local_name(node["name"]) == name:
        return node
    for child in node["children"]:
        result = _find_descendant(child, name)
        if result is not None:
            return result
    return None


def _is_weekday(node):
    text = "".join(node["text"]).strip()
    return text.strip("(). ").casefold() in WEEKDAYS


def _date_markup(node, raw):
    closing_start = raw.rfind(b"</", node["open_end"], node["end"])
    content = raw[node["open_end"]:closing_start]
    rendition = node["attrs"].get("rendition")
    attribute = f" rendition={quoteattr(rendition)}" if rendition else ""
    return f'<date type="weekday"{attribute}>'.encode("utf-8") + content + b"</date>"


def _format_metadata(raw):
    root = _parse_xml(raw)
    body = _find_descendant(root, "body") if root else None
    div = next(
        (node for node in body["children"] if _local_name(node["name"]) == "div"),
        None,
    ) if body else None
    if div is None:
        return raw

    children = div["children"]
    paragraph_index = next(
        (i for i, node in enumerate(children) if _local_name(node["name"]) == "p"),
        None,
    )
    if paragraph_index is None:
        return raw

    start = paragraph_index
    while start > 0 and _local_name(children[start - 1]["name"]) in {"add", "dateline"}:
        start -= 1
    if start == paragraph_index:
        return raw

    metadata = children[start:paragraph_index]
    line_start = raw.rfind(b"\n", 0, metadata[0]["start"]) + 1
    indent = raw[line_start:metadata[0]["start"]]
    if indent.strip():
        return raw
    newline = b"\r\n" if b"\r\n" in raw else b"\n"
    edits = []

    for left, right in zip(metadata, children[start + 1:paragraph_index + 1]):
        gap = raw[left["end"]:right["start"]]
        if not gap.strip() and gap != newline + indent:
            edits.append((left["end"], right["start"], newline + indent))

    for node in metadata:
        if _local_name(node["name"]) != "dateline":
            continue
        dates = node["children"]
        if not dates or any(
            _local_name(date["name"]) != "date" or date["attrs"].get("type") != "weekday"
            for date in dates
        ):
            continue
        closing_start = raw.rfind(b"</", node["open_end"], node["end"])
        boundaries = [(node["open_end"], dates[0]["start"], newline + indent + b"   ")]
        boundaries.extend(
            (left["end"], right["start"], newline + indent + b"   ")
            for left, right in zip(dates, dates[1:])
        )
        boundaries.append((dates[-1]["end"], closing_start, newline + indent))
        for gap_start, gap_end, replacement in boundaries:
            gap = raw[gap_start:gap_end]
            if not gap.strip() and gap != replacement:
                edits.append((gap_start, gap_end, replacement))

    for start, end, replacement in sorted(edits, key=lambda edit: edit[0], reverse=True):
        raw = raw[:start] + replacement + raw[end:]
    return raw


def _transform_xml(raw):
    root = _parse_xml(raw)
    if root is None:
        return raw

    body = _find_descendant(root, "body")
    if body is None:
        return raw
    first_div = next(
        (node for node in body["children"] if _local_name(node["name"]) == "div"),
        None,
    )
    if first_div is None:
        return raw

    paragraph = next(
        (node for node in first_div["children"] if _local_name(node["name"]) == "p"),
        None,
    )
    edits = []

    if paragraph is not None:
        parts = []
        date_parts = []
        dateline_inserted = False
        removed_nodes = []
        removed_gaps = []
        previous_end = paragraph["open_end"]

        for child in paragraph["children"]:
            gap_start = previous_end
            if raw[gap_start:child["start"]].strip():
                break

            tag = _local_name(child["name"])
            if tag == "lb":
                removed_nodes.append(child)
            elif tag == "add":
                removed_nodes.append(child)
                parts.append(("add", raw[child["start"]:child["end"]]))
            elif tag == "seg" and _is_weekday(child):
                removed_nodes.append(child)
                date_parts.append(_date_markup(child, raw))
                if not dateline_inserted:
                    parts.append(("dateline", None))
                    dateline_inserted = True
            else:
                break
            removed_gaps.append((gap_start, child["start"], b""))
            previous_end = child["end"]

        if date_parts or any(kind == "add" for kind, _ in parts):
            dateline = (
                b"<dateline>" + b"".join(date_parts) + b"</dateline>"
                if date_parts
                else b""
            )
            insertion = b"".join(
                value if kind == "add" else dateline for kind, value in parts
            )
            edits.append((paragraph["start"], paragraph["start"], insertion))
            edits.extend((node["start"], node["end"], b"") for node in removed_nodes)
            edits.extend(removed_gaps)
            for node in removed_nodes:
                line_end = raw.find(b"\n", node["end"])
                if line_end < 0:
                    continue
                trailing_space = raw[node["end"]:line_end]
                if trailing_space and not trailing_space.strip(b" \t\r"):
                    edits.append((node["end"], line_end, b""))

    head = next(
        (node for node in first_div["children"] if _local_name(node["name"]) == "head"),
        None,
    )
    if first_div["attrs"].get("hand") and head is not None:
        edits.append((first_div["start"], first_div["start"], raw[head["start"]:head["end"]]))
        edits.append((head["start"], head["end"], b""))

    for start, end, replacement in sorted(edits, key=lambda edit: edit[0], reverse=True):
        raw = raw[:start] + replacement + raw[end:]
    return _format_metadata(raw)


def process_file(filepath):
    try:
        original = filepath.read_bytes()
        updated = _transform_xml(original)
    except (OSError, expat.ExpatError, ValueError) as error:
        print(f"SKIPPED (XML error): {filepath}: {error}")
        return

    if updated != original:
        filepath.write_bytes(updated)
        print(f"UPDATED: {filepath}")


if __name__ == "__main__":
    for filepath in DIRECTORY.rglob("*.xml"):
        process_file(filepath)
