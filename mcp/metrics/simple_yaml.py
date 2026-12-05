"""A small subset of YAML, enough for metrics.yml: the standard library has no YAML parser.

Supported: nested mappings by indentation (spaces only), `key: value`, block lists (`- item`), flow lists
(`[a, "b, c"]`), quoted and plain scalars, whole numbers, decimals, true/false/null and `#` comments.
Anything else (anchors, multi-line strings, flow mappings, tabs) is refused with the line number.
"""
import re

INDENT = "  "
NUMBER = re.compile(r"-?\d+(\.\d+)?")
PLAIN_WORDS = {"true": True, "false": False, "null": None, "~": None}
NEEDS_QUOTES = re.compile(r"[:#,\[\]{}&*!|>'\"%@`]|^\s|\s$|^-")


class YamlError(ValueError):
    pass


# ------------------------------------------------------------------ reading
def parse(text):
    """The document as dicts, lists and scalars. An empty document is an empty dict."""
    lines = meaningful_lines(text)
    if not lines:
        return {}
    value, next_index = parse_block(lines, 0, lines[0]["indent"])
    if next_index < len(lines):
        raise error(lines[next_index], "unexpected indentation")
    return value


def meaningful_lines(text):
    """[{number, indent, content}] of the lines that are neither blank nor only a comment."""
    lines = []
    for number, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[:len(raw) - len(raw.lstrip())]:
            raise YamlError(f"line {number}: use spaces, not tabs, to indent")
        content = strip_comment(raw).rstrip()
        if not content.strip():
            continue
        indent = len(content) - len(content.lstrip(" "))
        lines.append({"number": number, "indent": indent, "content": content.strip()})
    return lines


def strip_comment(line):
    """The line without a `#` comment; a `#` inside quotes is text."""
    quote = None
    for position, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
            continue
        if char in "'\"":
            quote = char
        starts_comment = char == "#" and (position == 0 or line[position - 1] == " ")
        if starts_comment:
            return line[:position]
    return line


def parse_block(lines, index, indent):
    """The mapping or list whose lines start at `index` with this indent. Returns (value, next index)."""
    if lines[index]["content"].startswith("- ") or lines[index]["content"] == "-":
        return parse_list(lines, index, indent)
    return parse_mapping(lines, index, indent)


def parse_list(lines, index, indent):
    items = []
    while index < len(lines) and lines[index]["indent"] == indent:
        line = lines[index]
        if not (line["content"].startswith("- ") or line["content"] == "-"):
            raise error(line, "expected a list item (- value)")
        items.append(parse_scalar(line["content"][1:].strip(), line))
        index += 1
    return items, index


def parse_mapping(lines, index, indent):
    mapping = {}
    while index < len(lines) and lines[index]["indent"] == indent:
        line = lines[index]
        key, rest = split_key(line)
        if key in mapping:
            raise error(line, f"{key!r} appears twice")
        index += 1
        if rest:
            mapping[key] = parse_value(rest, line)
            continue
        has_nested_block = index < len(lines) and lines[index]["indent"] > indent
        if has_nested_block:
            mapping[key], index = parse_block(lines, index, lines[index]["indent"])
        else:
            mapping[key] = None
    return mapping, index


def split_key(line):
    """(key, rest) of a `key: rest` line. A plain key ends at the first `: ` or at a final `:`, so
    `gitlab:group/inv:` is the key `gitlab:group/inv`."""
    content = line["content"]
    if content[0] in "'\"":
        key, length = read_quoted(content, line)
        rest = content[length:].lstrip()
        if not rest.startswith(":"):
            raise error(line, "expected : after the key")
        return key, rest[1:].strip()
    separator = content.find(": ")
    if separator == -1 and content.endswith(":"):
        return content[:-1].strip(), ""
    if separator == -1:
        raise error(line, "expected key: value")
    return content[:separator].strip(), content[separator + 2:].strip()


def parse_value(text, line):
    if text.startswith("["):
        return parse_flow_list(text, line)
    if text[0] in "{&*|>!":
        raise error(line, "only plain values, quoted values and [lists] are supported")
    return parse_scalar(text, line)


def parse_flow_list(text, line):
    """`[a, "b, c", 3]` as a list. Items cannot be lists themselves."""
    if not text.endswith("]"):
        raise error(line, "a [list] must end on the same line")
    inside = text[1:-1].strip()
    items = []
    while inside:
        item, inside = next_flow_item(inside, line)
        items.append(item)
    return items


def next_flow_item(text, line):
    """(the first item, the text after its comma)."""
    if text[0] in "'\"":
        item, length = read_quoted(text, line)
        rest = text[length:].strip()
    else:
        comma = text.find(",")
        raw = text if comma == -1 else text[:comma]
        if raw.strip().startswith("["):
            raise error(line, "lists inside lists are not supported")
        item = parse_scalar(raw.strip(), line)
        rest = "" if comma == -1 else text[comma:]
    if rest and not rest.startswith(","):
        raise error(line, "expected a comma between list items")
    return item, rest[1:].strip()


def parse_scalar(text, line):
    if not text:
        return None
    if text[0] in "'\"":
        value, length = read_quoted(text, line)
        if text[length:].strip():
            raise error(line, "unexpected text after a quoted value")
        return value
    if text[0] in "[{&*|>!":
        raise error(line, f"unsupported value {text!r}")
    if text.lower() in PLAIN_WORDS:
        return PLAIN_WORDS[text.lower()]
    if NUMBER.fullmatch(text):
        return float(text) if "." in text else int(text)
    return text


def read_quoted(text, line):
    """(value, characters used) of the quoted string at the start of `text`."""
    quote = text[0]
    value, position = [], 1
    while position < len(text):
        char = text[position]
        if quote == '"' and char == "\\" and position + 1 < len(text):
            value.append(text[position + 1])
            position += 2
            continue
        doubled_single_quote = quote == "'" and text[position:position + 2] == "''"
        if doubled_single_quote:
            value.append("'")
            position += 2
            continue
        if char == quote:
            return "".join(value), position + 1
        value.append(char)
        position += 1
    raise error(line, "a quoted value is not closed")


def error(line, problem):
    return YamlError(f"line {line['number']}: {problem}")


# ------------------------------------------------------------------ writing
def dump(mapping):
    """The mapping as text that parse() reads back the same. Lists of scalars are written as [flow lists]."""
    return "".join(dump_mapping(mapping, 0))


def dump_mapping(mapping, depth):
    lines = []
    for key, value in mapping.items():
        prefix = f"{INDENT * depth}{scalar_text(key)}:"
        if isinstance(value, dict):
            lines.append(prefix + "\n")
            lines += dump_mapping(value, depth + 1)
        elif isinstance(value, list):
            lines.append(f"{prefix} [{', '.join(scalar_text(item) for item in value)}]\n")
        else:
            lines.append(f"{prefix} {scalar_text(value)}\n")
    return lines


def scalar_text(value):
    if value is True or value is False:
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return f"{value:g}" if isinstance(value, float) else str(value)
    return quoted_if_needed(str(value))


def quoted_if_needed(text):
    reads_as_something_else = text.lower() in PLAIN_WORDS or NUMBER.fullmatch(text) is not None
    if text and not reads_as_something_else and not NEEDS_QUOTES.search(text):
        return text
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'
