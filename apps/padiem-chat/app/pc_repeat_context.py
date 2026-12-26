"""Point repeated lines directly at retained text in a later assistant reply."""

from dataclasses import dataclass, field


@dataclass(slots=True, eq=False)
class _State:
    length: int = 0
    end: tuple[int, int] = (0, 0)
    edges: dict[str | None, "_State"] = field(default_factory=dict)

    def append(self, line, end, links):
        """Extend a suffix automaton by one whole line, not one character."""
        tail = _State(self.length + 1, end)
        state = self
        while line not in state.edges:
            state.edges[line] = tail
            if state not in links:
                links[tail] = state
                return tail
            state = links[state]
        target = state.edges[line]
        if target.length == state.length + 1:
            links[tail] = target
        else:
            clone = _State(state.length + 1, target.end, target.edges.copy())
            links[clone] = links[target]
            links[target] = links[tail] = clone
            while state and state.edges.get(line) is target:
                state.edges[line] = clone
                state = links.get(state)
        return tail


def fold_repeated_lines(history: tuple[dict[str, str], ...]) -> list[dict[str, str]]:
    rendered = list(history)
    replies = [i for i, item in enumerate(history) if item["role"] == "assistant"]
    if len(replies) < 2:
        return rendered
    root = tail = _State()
    # Keep suffix links separate so the temporary index has no reference cycles.
    links = {}
    for number, i in enumerate(reversed(replies)):
        lines = history[i]["content"].split("\n")
        output = []
        start = 0
        while start < len(lines):
            state, stop = root, start
            while stop < len(lines) and lines[stop] in state.edges:
                state = state.edges[lines[stop]]
                stop += 1
            count = stop - start
            if count >= 2:
                reply, last = state.end
                note = f"(아래 {number - reply}번째 답 {last - count + 1}~{last}행과 같음)"
                block = "\n".join(lines[start:stop])
                if len(note) < len(block) and len(note.encode()) < len(block.encode()):
                    output.append((note, None))
                    start = stop
                    continue
            output.append((lines[start], lines[start]))
            start += 1
        rendered[i] = {**history[i], "content": "\n".join(text for text, _ in output)}
        if i != replies[0]:
            # Only literal runs are searchable. None separates both notes and answers.
            tail = tail.append(None, (number, 0), links)
            for row, (_, literal) in enumerate(output, 1):
                tail = tail.append(literal, (number, row), links)
    return rendered
