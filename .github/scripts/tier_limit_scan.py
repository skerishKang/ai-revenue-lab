"""Find numeric bounds in product code. Each finding has a source location and reason.

Three shapes were added for #9316. What each one treats as a bound, and what it does not:

``range`` - a comparison that bounds a value above by a number written in place
(``1 <= x <= N``, ``if x > N: raise``, ``len(x) <= N``). The polarity is read from the
code: every ``not`` turns the test around, and so does an ``if`` whose body leaves (raise,
return, continue, break), because the code after such a guard runs only when the test
fails. Only the side that then reads "the value is at most N" is a bound. Not a bound: a lower bound or emptiness check
(``x < 1``, ``len(parts) < 2``), a number of 1 or less, a comparison against a named
constant (the constant is governed where it is defined), an index or position, a
protocol or encoding width (2**k - 1, Unicode ranges, ``ord``/character names, ports),
a time-of-day field, a status or exit code, a ratio or score, a version number, and a
branch that carries on or a fast path that returns (``if size > N: use_other_path()``,
``if len(x) <= N: return x``): larger values are still served there.

``member`` - the member row used without a grade lookup: a field of ``MEMBER_LIMITS``
read outside a parameter default, the member row passed as a call argument, or a
``*_MEMBER`` constant from the tier tables. Not a bound: a parameter default or a
``default=`` argument (the "unknown grade is the member row" fallback), and returning or
comparing the row itself.

``constant`` - an ALL_CAPS numeric constant whose name ends in a size, count or time
unit the name rule missed (``*_PAGE_SIZE``, ``*_CHARS``, ``*_ROWS``, ``*_DAYS`` ...), in
``_MEMBER``, or in ``_DEFAULT`` after a bound name. Not a bound: a minimum, the width of
an identifier, code, key or digest, and a list or mapping that merely holds numbers.
"""
from __future__ import annotations

import ast
import bisect
import io
import re
import tokenize
from typing import NamedTuple

BOUND = re.compile(
    r"(?:^|_)(?:max(?:imum)?|limits?|caps?|ceilings?|timeouts?|deadlines?)(?:_|$)"
    r"|_(?:bytes|seconds|millis|milliseconds|ms)$", re.I,
)
KEEP = re.compile(r"(?:#|//|/\*)\s*tier-limit-keep:\s*[1-6]\s+[\w][^\r\n]*")
NUMBER = r"(?:0[xX][\da-fA-F_]+|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?)"
VALUE = rf"{NUMBER}(?:[ \t]*(?:\*\*|[*/+-])[ \t]*{NUMBER})*"
TOKENS = re.compile(
    r"""(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)|(?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\x60(?:\\.|[^\x60\\])*\x60)"""
)
ASSIGN = re.compile(
    rf"""(?P<key>["']?[A-Za-z_$][\w$]*["']?)\s*(?::\s*(?:number|int|float|long|Duration)\s*)?(?:=|:)\s*\(?\s*({VALUE})"""
)
INLINE = re.compile(
    rf"(?:\.(?:length|size)\s*>=?\s*{VALUE}|\.slice\(\s*[^,()\n]+,\s*{VALUE}"
    rf"|(?:AbortSignal\.timeout|Math\.min)\(\s*{VALUE}|Math\.min\(\s*[^,\n]+,\s*{VALUE})",
)

# -- #9316 shape 3: units the name rule missed, on constant-style names only.
CONSTANT_NAME = re.compile(r"_?[A-Z][A-Z0-9_]*")
CONSTANT_UNITS = frozenset({
    "SIZE", "CHARS", "ROWS", "LINES", "PAGES", "CELLS", "ITEMS", "FILES", "PARTS", "TOKENS",
    "BLOCK", "CHUNK", "BATCH", "LENGTH", "LEN", "DEPTH",
    "MINUTES", "HOURS", "DAYS", "TTL", "INTERVAL", "ATTEMPTS", "RETRIES", "ROUNDS",
})
# A minimum, or the width of an identifier, code, key or digest, is not a bound.
CONSTANT_NOT = re.compile(r"MIN|MINIMUM|HEX|DIGITS|DIGEST|HASH|FINGERPRINT|ID\d*|CODE|TAG|CURSOR|NONCE|SALT|KEY|SECRET")

# -- #9316 shape 1: what a bounded comparison is not.
# Integer and encoding widths: 2**k - 1, the JavaScript safe integer and Unicode ranges.
RANGE_WIDTHS = frozenset(
    {2 ** bits - 1 for bits in (7, 8, 15, 16, 31, 32, 53, 63, 64)}
    | {2 ** 53, 2 ** 63, 2 ** 64, 0x10FFFF, 0xD7FF, 0xD800, 0xDBFF, 0xDC00, 0xDFFF, 0xE000, 0xFFFD}
)
# Index, encoding, time-of-day, status code, ratio/score, port and version names.
RANGE_NOT = re.compile(
    r"(?:^|_)(?:i|j|k|idx|index|pos|position"
    r"|ord|ch|char|codepoint|byte|keycode|code_unit|code_point"
    r"|hour|minute|second|sec|month|day|weekday"
    r"|status|code|returncode|errno"
    r"|percent|percentage|pct|ratio|scores?|points|temperature|quality|progress|confidence|coverage|opacity|alpha"
    r"|port|version|major|minor)$", re.I,
)

# -- #9316 shape 2: the member row and the tables it comes from.
MEMBER_ROW = "MEMBER_LIMITS"
TIER_TABLES = ("tier_limits", "pc_tool_limits")


class Finding(NamedTuple):
    line: int
    reason: str
    expression: str


def bound_name(name: str) -> bool:
    return bool(BOUND.search(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)))


def constant_bound(name: str) -> bool:
    """A constant-style name that names a bound the name rule above does not see."""
    if not CONSTANT_NAME.fullmatch(name) or bound_name(name):
        return False
    tokens = name.strip("_").split("_")
    if tokens[-1] == "MEMBER":
        return True
    if tokens[-1] == "DEFAULT":
        tokens = tokens[:-1]
        if tokens and bound_name("_".join(tokens)):
            return True
    if not tokens or any(CONSTANT_NOT.fullmatch(token) for token in tokens):
        return False
    return tokens[-1] in CONSTANT_UNITS


def numeric(node):
    return node is not None and any(
        isinstance(child, ast.Constant) and type(child.value) in (int, float)
        for child in ast.walk(node)
    )


def name_of(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def literal(node):
    """The value of a number written in place (``65536``, ``64 * 1024``, ``1 << 20``), else None."""
    if isinstance(node, ast.Constant):
        return node.value if type(node.value) in (int, float) else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = literal(node.operand)
        return None if value is None else (-value if isinstance(node.op, ast.USub) else value)
    if isinstance(node, ast.BinOp):
        left, right = literal(node.left), literal(node.right)
        if left is None or right is None:
            return None
        try:
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.LShift):
                return left << right
            if isinstance(node.op, ast.Pow) and abs(right) <= 64:
                return left ** right
        except (TypeError, ValueError, OverflowError):
            return None
    return None


def subject(node) -> str:
    """The name a compared value goes by: ``int(row["size"])`` -> ``size``."""
    while isinstance(node, ast.Call) and node.args and name_of(node.func) in {"int", "float", "abs", "round"}:
        node = node.args[0]
    if isinstance(node, ast.Call):
        if name_of(node.func) == "get" and node.args and isinstance(node.args[0], ast.Constant) \
                and isinstance(node.args[0].value, str):
            return node.args[0].value
        return name_of(node.func)
    if isinstance(node, ast.Subscript):
        if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            return node.slice.value
        return subject(node.value)
    return name_of(node)


def leaves(body) -> bool:
    """Whether an ``if`` body is a guard: the code after it runs only when the test fails."""
    return any(isinstance(statement, (ast.Raise, ast.Return, ast.Continue, ast.Break)) for statement in body)


def length_site(node) -> bool:
    """The existing ``len(x) > N`` rule, unchanged."""
    parts = [node.left, *node.comparators]
    for left, op, right in zip(parts, node.ops, parts[1:]):
        if isinstance(op, (ast.Lt, ast.LtE)):
            left, right = right, left
        elif not isinstance(op, (ast.Gt, ast.GtE)):
            continue
        if isinstance(left, ast.Call) and name_of(left.func) == "len" and numeric(right):
            return True
    return False


def turned(node, parents) -> bool:
    """Whether the comparison is read the other way round where it stands."""
    flips = 0
    while node in parents:
        parent = parents[node]
        if isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.Not):
            flips += 1
        elif isinstance(parent, ast.If):
            flips += leaves(parent.body)
            break
        elif isinstance(parent, (ast.stmt, ast.IfExp, ast.comprehension, ast.Lambda)):
            break
        node = parent
    return flips % 2 == 1


def range_site(node, parents) -> bool:
    """#9316 shape 1: a value bounded above by a number written in place."""
    parts = [node.left, *node.comparators]
    flipped = None
    for left, op, right in zip(parts, node.ops, parts[1:]):
        if not isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
            continue
        low, high = literal(left), literal(right)
        if (low is None) == (high is None):
            continue
        value, bound = (right, low) if low is not None else (left, high)
        below = isinstance(op, (ast.Lt, ast.LtE)) == (high is not None)
        if flipped is None:
            flipped = turned(node, parents())
        if below == flipped or bound <= 1 or bound in RANGE_WIDTHS or RANGE_NOT.search(subject(value)):
            continue
        return True
    return False


def member_row(node, rows) -> bool:
    name = name_of(node)
    return name == MEMBER_ROW or name.endswith("_" + MEMBER_ROW) or (bool(name) and name in rows)


def in_default(node, parents) -> bool:
    while node in parents:
        node = parents[node]
        if isinstance(node, ast.arguments) or (isinstance(node, ast.keyword) and node.arg == "default"):
            return True
        if isinstance(node, ast.stmt):
            return False
    return False


def python_sites(tree):
    nodes = list(ast.walk(tree))
    links = {}

    def parents():
        # Built on first use: most files have no comparison or member row to place.
        if not links:
            links.update((child, parent) for parent in nodes for child in ast.iter_child_nodes(parent))
        return links

    rows, member_constants = set(), set()
    for node in nodes:
        if isinstance(node, ast.ImportFrom) and (node.module or "").rsplit(".", 1)[-1] in TIER_TABLES:
            for alias in node.names:
                if alias.name == "MEMBER_LIMITS":
                    rows.add(alias.asname or alias.name)
                elif alias.name.endswith("_MEMBER"):
                    member_constants.add(alias.asname or alias.name)
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
            for target in targets:
                if bound_name(name_of(target)) and numeric(node.value):
                    yield node.value, "assignment", name_of(target)
                elif constant_bound(name_of(target)) and numeric(node.value) \
                        and not isinstance(node.value, (ast.Dict, ast.List, ast.Set, ast.Tuple)):
                    yield node.value, "constant", name_of(target)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            args = node.args
            positional = args.posonlyargs + args.args
            defaults = list(zip(reversed(positional), reversed(args.defaults)))
            for arg, value in defaults + list(zip(args.kwonlyargs, args.kw_defaults)):
                if bound_name(arg.arg) and numeric(value):
                    yield value, "default", arg.arg
        elif isinstance(node, ast.keyword) and bound_name(node.arg or "") and numeric(node.value):
            yield node.value, "argument", node.arg
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    if bound_name(key.value) and numeric(value):
                        yield value, "schema", key.value
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            if numeric(node.slice.upper):
                yield node, "slice", ""
        elif isinstance(node, ast.Compare):
            if length_site(node):
                yield node, "length", ""
            elif range_site(node, parents):
                yield node, "range", ""
        elif isinstance(node, ast.Call):
            name = name_of(node.func)
            values = node.args[1:2] if name == "wait_for" else node.args
            if name in {"timeout", "Timeout", "wait_for", "min"} and any(map(numeric, values)):
                yield node, "call", name
            for value in [*node.args, *(keyword.value for keyword in node.keywords if keyword.arg != "default")]:
                if isinstance(value, ast.Name) and member_row(value, rows):
                    yield value, "member", "row"
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            if member_row(node.value, rows) and not in_default(node, parents()):
                yield node, "member", node.attr
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id.endswith("_MEMBER"):
            stem = node.id[:-len("_MEMBER")]
            if (node.id in member_constants or bound_name(stem) or constant_bound(stem)) \
                    and not in_default(node, parents()):
                yield node, "member", node.id


# Python 3.13 ast.dump() omits empty lists and optional None fields by default;
# earlier versions print them. The allowlist fingerprints use the 3.13 form,
# so build that same text on every interpreter version.
_OPTIONAL_FIELDS = frozenset({
    "AnnAssign.value", "Assert.msg", "Assign.type_comment", "AsyncFor.type_comment",
    "AsyncFunctionDef.returns", "AsyncFunctionDef.type_comment", "AsyncWith.type_comment",
    "Constant.kind", "ExceptHandler.type", "ExceptHandler.name", "For.type_comment",
    "FormattedValue.format_spec", "FunctionDef.returns", "FunctionDef.type_comment",
    "ImportFrom.module", "ImportFrom.level", "MatchAs.pattern", "MatchAs.name",
    "MatchMapping.rest", "MatchStar.name", "ParamSpec.default_value", "Raise.exc",
    "Raise.cause", "Return.value", "Slice.lower", "Slice.upper", "Slice.step",
    "TypeVar.bound", "TypeVar.default_value", "TypeVarTuple.default_value",
    "With.type_comment", "Yield.value", "alias.asname", "arg.annotation",
    "arg.type_comment", "arguments.vararg", "arguments.kwarg", "keyword.arg",
    "match_case.guard", "withitem.optional_vars",
})


def stable_dump(node):
    if isinstance(node, ast.AST):
        args = []
        for name in node._fields:
            try:
                value = getattr(node, name)
            except AttributeError:
                continue
            if value is None and f"{type(node).__name__}.{name}" in _OPTIONAL_FIELDS:
                continue
            if isinstance(value, list) and not value:
                continue
            args.append(f"{name}={stable_dump(value)}")
        return f"{type(node).__name__}({', '.join(args)})"
    if isinstance(node, list):
        return "[" + ", ".join(stable_dump(item) for item in node) + "]"
    return repr(node)


def python_findings(source):
    comments = {
        token.start[0] for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT and KEEP.fullmatch(token.string)
    }
    for node, reason, name in python_sites(ast.parse(source)):
        if node.lineno not in comments and node.end_lineno not in comments:
            yield Finding(node.lineno, reason, name + " " + stable_dump(node))


def text_findings(source):
    starts = [match.start() for match in re.finditer("\n", source)]
    comments = set()

    def mask(match):
        token = match.group()
        if match.lastgroup == "comment":
            if KEEP.fullmatch(token):
                comments.add(bisect.bisect_left(starts, match.start()) + 1)
        elif re.fullmatch(r"[\w$]+", token[1:-1]) and (bound_name(token[1:-1]) or constant_bound(token[1:-1])):
            return token
        return re.sub(r"[^\n]", " ", token)

    code = TOKENS.sub(mask, source)
    for pattern in (ASSIGN, INLINE):
        for match in pattern.finditer(code):
            reason = "inline"
            if pattern is ASSIGN:
                key = match["key"].strip("\"'")
                reason = "assignment" if bound_name(key) else "constant" if constant_bound(key) else ""
                if not reason:
                    continue
            line = bisect.bisect_left(starts, match.start()) + 1
            end = bisect.bisect_left(starts, match.end() - 1) + 1
            if line not in comments and end not in comments:
                yield Finding(line, reason, re.sub(r"\s+", "", match.group()))
