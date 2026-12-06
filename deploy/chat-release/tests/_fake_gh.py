"""A stand-in for ``gh`` (or ``git``) driven by a plan file; never touches the network.

FAKE_GH_PLAN names a JSON file: {"state": path, "log": path, "rules": [rule, ...]}.
A rule is {"match": text, "method": "GET"|"POST", "responses": [response, ...]}; the
first rule whose text occurs in the joined arguments (and whose method fits) answers,
the n-th call getting the n-th response and the last one repeating. A response is
{"exit": 0, "stdout": "...", "stderr": "...", "sleep": seconds}. Every call is
appended to the log with its arguments and standard input.
"""
import json
import os
import sys
import time

plan = json.load(open(os.environ["FAKE_GH_PLAN"], encoding="utf-8"))
argv = sys.argv[1:]
joined = " ".join(argv)
method = "POST" if "--method POST" in joined else "GET"
stdin = sys.stdin.read()
try:
    state = json.load(open(plan["state"], encoding="utf-8"))
except OSError:
    state = {}
response = {"exit": 99, "stderr": "fake: no rule for this call"}
for rule in plan["rules"]:
    if rule["match"] in joined and rule.get("method", "GET") == method:
        key = rule["match"] + "|" + method
        count = state.get(key, 0)
        state[key] = count + 1
        replies = rule["responses"]
        response = replies[min(count, len(replies) - 1)]
        break
json.dump(state, open(plan["state"], "w", encoding="utf-8"))
with open(plan["log"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "method": method, "stdin": stdin}) + "\n")
if response.get("sleep"):
    time.sleep(response["sleep"])
sys.stdout.write(response.get("stdout", ""))
sys.stderr.write(response.get("stderr", ""))
sys.exit(response.get("exit", 0))
