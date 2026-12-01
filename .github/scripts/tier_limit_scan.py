"""Find numeric bounds in product code. Each finding has a source location and reason."""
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


class Finding(NamedTuple):
    line: int
    reason: str
    expression: str


def bound_name(name: str) -> bool:
    return bool(BOUND.search(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)))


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


def python_sites(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
            for target in targets:
                if bound_name(name_of(target)) and numeric(node.value):
                    yield node.value, "assignment", name_of(target)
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
            parts = [node.left, *node.comparators]
            for left, op, right in zip(parts, node.ops, parts[1:]):
                if isinstance(op, (ast.Lt, ast.LtE)):
                    left, right = right, left
                elif not isinstance(op, (ast.Gt, ast.GtE)):
                    continue
                if isinstance(left, ast.Call) and name_of(left.func) == "len" and numeric(right):
                    yield node, "length", ""
                    break
        elif isinstance(node, ast.Call):
            name = name_of(node.func)
            values = node.args[1:2] if name == "wait_for" else node.args
            if name in {"timeout", "Timeout", "wait_for", "min"} and any(map(numeric, values)):
                yield node, "call", name


def python_findings(source):
    comments = {
        token.start[0] for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT and KEEP.fullmatch(token.string)
    }
    for node, reason, name in python_sites(ast.parse(source)):
        if node.lineno not in comments and node.end_lineno not in comments:
            yield Finding(node.lineno, reason, name + " " + ast.dump(node))


def text_findings(source):
    starts = [match.start() for match in re.finditer("\n", source)]
    comments = set()

    def mask(match):
        token = match.group()
        if match.lastgroup == "comment":
            if KEEP.fullmatch(token):
                comments.add(bisect.bisect_left(starts, match.start()) + 1)
        elif bound_name(token[1:-1]) and re.fullmatch(r"[\w$]+", token[1:-1]):
            return token
        return re.sub(r"[^\n]", " ", token)

    code = TOKENS.sub(mask, source)
    for pattern in (ASSIGN, INLINE):
        for match in pattern.finditer(code):
            if pattern is ASSIGN and not bound_name(match["key"].strip("\"'")):
                continue
            line = bisect.bisect_left(starts, match.start()) + 1
            end = bisect.bisect_left(starts, match.end() - 1) + 1
            if line not in comments and end not in comments:
                reason = "assignment" if pattern is ASSIGN else "inline"
                yield Finding(line, reason, re.sub(r"\s+", "", match.group()))
