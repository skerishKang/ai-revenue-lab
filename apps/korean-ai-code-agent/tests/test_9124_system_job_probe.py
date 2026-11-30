"""#9124 - the PC probe's SYSTEM job bundle observation, its wire rules, and the JS expression.

Pure validator tests and the real probe expression run in Node against a fake filesystem. No real PC,
no MeshCentral and no database. No import from another test module; every call is bounded.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from kagent.local_agent_mesh_helper_ready import AGENT_HELPER_READY_JS
from padiem_ai_core.pc_helper_ready import HelperReadyError, validate_helper_ready

READY = {"task_present": True, "install_dir_present": True, "pipe_open": True,
         "interactive_session": True, "helper_build": "9f2acb5916c0"}
FOLDER = r"C:\ProgramData\Padiem"
BUNDLE = FOLDER + r"\padiem-system-helper"
IMAGE = BUNDLE + r"\padiem-system-helper.exe"
RUNTIME = BUNDLE + r"\_internal"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def test_the_key_is_optional_and_absent_means_not_observed():
    assert "system_helper_present" not in validate_helper_ready(READY)


@pytest.mark.parametrize("value", [True, False])
def test_a_real_boolean_is_kept(value):
    assert validate_helper_ready({**READY, "system_helper_present": value})["system_helper_present"] is value


@pytest.mark.parametrize("value", [None, "yes", "true", 1, 0, [], {}])
def test_any_other_value_is_not_known_and_never_rejects_the_report(value):
    result = validate_helper_ready({**READY, "system_helper_present": value})
    assert result["system_helper_present"] is None
    assert result["helper_build"] == READY["helper_build"]


def test_the_other_fields_are_still_checked_strictly():
    with pytest.raises(HelperReadyError):
        validate_helper_ready({**READY, "helper_build": "NOT-HEX", "system_helper_present": True})


def test_the_server_judgment_can_never_arrive_from_the_wire():
    with pytest.raises(HelperReadyError):
        validate_helper_ready({**READY, "system_job_support": True})


def _probe(cases):
    """Run the shipped expression once per case; return each case's JSON result."""
    payload = {"source": AGENT_HELPER_READY_JS, "cases": cases}
    script = r"""
const vm = require('node:vm');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const out = [];
for (const item of input.cases) {
  const present = new Set(item.files);
  const reads = {
    existsSync: (path) => {
      if (item.throws) throw new Error('unavailable');
      return present.has(path);
    },
    readdirSync: () => [],
    statSync: () => ({size: 1}),
    readFileSync: () => Buffer.from('{}', 'utf8'),
  };
  // Any other fs member (a write, a delete, a stream) fails the case.
  const fs = new Proxy(reads, {get(target, name) {
    if (!Object.prototype.hasOwnProperty.call(target, name)) throw new Error('unexpected fs member ' + String(name));
    return target[name];
  }});
  const context = vm.createContext({Buffer,
    process: {platform: 'win32', env: {windir: 'C:\\Windows', ProgramData: 'C:\\ProgramData'}},
    require: (name) => {
      if (name === 'fs') return fs;
      if (name === 'SHA256Stream') return {create: () => ({syncHash: (d) => require('node:crypto').createHash('sha256').update(d).digest()})};
      if (name === 'user-sessions') return {Current: () => ({})};
      throw new Error('unexpected module ' + name);
    }});
  const raw = vm.runInContext(input.source.replace('__PADIEM_REQUEST_ID__', '"probe-1"'), context);
  out.push(JSON.parse(JSON.stringify(raw)));
}
process.stdout.write(JSON.stringify(out));
"""
    completed = subprocess.run(
        ["node", "-e", script], input=json.dumps(payload), text=True, encoding="utf-8",
        capture_output=True, timeout=30)
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


@needs_node
def test_a_complete_bundle_is_reported_as_true():
    [result] = _probe([{"files": [IMAGE, RUNTIME]}])
    assert result["ok"] is True
    assert result["system_helper_present"] is True


@needs_node
@pytest.mark.parametrize("files", [[], [IMAGE], [RUNTIME], [FOLDER + r"\padiem-system-helper.exe", RUNTIME],
                                   [r"C:\Other\padiem-system-helper\padiem-system-helper.exe", RUNTIME]])
def test_an_incomplete_or_elsewhere_bundle_is_not_reported(files):
    [result] = _probe([{"files": files}])
    assert result["ok"] is True
    assert "system_helper_present" not in result


@needs_node
def test_an_unreadable_location_is_not_reported_and_the_probe_still_answers():
    [result] = _probe([{"files": [IMAGE, RUNTIME], "throws": True}])
    assert result["ok"] is True
    assert "system_helper_present" not in result


@needs_node
def test_the_expression_still_names_only_the_read_calls_it_always_had():
    import re
    assert set(re.findall(r"fs\.([A-Za-z]+)\(", AGENT_HELPER_READY_JS)) == {
        "existsSync", "readdirSync", "statSync", "readFileSync"}
