"""One-shot shell material, reachable only through an authenticated Mesh claim."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from padiem_ai_core.pc_shell_selection import (
    GIT_BASH_CANDIDATES, GIT_BASH_PATH_RELATIVES, GIT_BASH_REGISTRY_KEYS, PC_SHELL_NAMES,
)
from padiem_ai_core.powershell_literal import ps_literal
from starlette.requests import Request
from starlette.responses import Response

from .oracle_mesh_http import _channel_source, _error, _read_body
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

SHELL_INPUT_PATH = "/api/claw/connector/mesh-reads/shell-input"
_PREFIX = "pc-shell-input:v1:"
_REF = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")
# Keep inline payloads inside the PC command line and user-helper transport.
_INLINE_COMMAND_BYTES = 7_000
_INLINE_CWD_CHARS = 240
_FETCH_KEYS = frozenset({"dispatch_id", "nonce", "marker", "expires", "proof"})
#: Where the PC helper that received the material itself puts the file it kept it in (#9124).
INPUT_FILE_MARK = "{padiem-shell-input-file}"


@dataclass(frozen=True, slots=True)
class ShellInput:
    ref: str
    scope: str
    digest: str
    shell: str

    def marker(self) -> str:
        return f"{_PREFIX}{self.ref}:{self.scope}:{self.digest}:{self.shell}"


def requires_reference(arguments) -> bool:
    return (len(arguments["command"].encode("utf-8")) > _INLINE_COMMAND_BYTES
            or len(arguments.get("cwd") or "") > _INLINE_CWD_CHARS)


def shell_input_ref(command) -> ShellInput | None:
    if not isinstance(command, str) or not command.startswith(_PREFIX):
        return None
    parts = command[len(_PREFIX):].split(":")
    if (len(parts) != 4 or not _REF.fullmatch(parts[0])
            or not all(_DIGEST.fullmatch(part) for part in parts[1:3])
            or parts[3] not in PC_SHELL_NAMES):
        return None
    return ShellInput(*parts)


def _scope(owner: str, run_id: str, device_id: str, user_mode: bool) -> str:
    return hashlib.sha256(json.dumps([owner, run_id, device_id, user_mode]).encode("utf-8")).hexdigest()


def staged_for(marker: ShellInput, row) -> bool:
    """Whether the marker was made for exactly this row's owner, run, PC and mode."""
    return marker.scope == _scope(row["user_id"], row["run_id"], row["device_id"], bool(row["user_mode"]))


def valid_shell_input_url(url) -> bool:
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and bool(parsed.hostname)
                and parsed.username is None and not parsed.query and not parsed.fragment
                and parsed.path == SHELL_INPUT_PATH)
    except ValueError:
        return False


def _public_url(request: Request) -> str | None:
    base = getattr(getattr(request.app.state, "settings", None), "public_base_url", None)
    if isinstance(base, str):
        url = base.rstrip("/") + SHELL_INPUT_PATH
        if valid_shell_input_url(url):
            return url
    return None


async def stage_shell_input(request: Request, *, material: str, owner: str, run_id: str,
                            device_id: str, user_mode: bool) -> ShellInput | None:
    call = getattr(getattr(request.app.state, "queue_client", None), "call", None)
    callback = _public_url(request)
    if not callable(call) or callback is None:
        return None
    shell = json.loads(material)["shell"]
    if shell not in PC_SHELL_NAMES:
        return None
    ref = ShellInput(
        secrets.token_hex(16), _scope(owner, run_id, device_id, user_mode),
        hashlib.sha256(material.encode("utf-8")).hexdigest(), shell,
    )
    accepted = await call("deposit_shell_input", ref=ref.ref, scope=ref.scope,
                          marker=ref.marker(), material=material, callback_url=callback)
    return ref if accepted is True else None


async def discard_shell_input(request: Request, ref: ShellInput) -> None:
    try:
        await request.app.state.queue_client.call("discard_shell_input", ref=ref.ref, scope=ref.scope)
    except Exception as exc:
        # The queue expires a value that could not be removed immediately.
        log_swallowed_failure(_LOG, event="oracle_mesh_shell_input", stage="discard_shell_input", exc=exc)


def _claim(body: dict) -> str:
    return json.dumps(
        [body[key] for key in ("dispatch_id", "nonce", "marker", "expires")],
        ensure_ascii=True, separators=(",", ":"),
    )


async def shell_input_launch(request: Request, dispatch: dict, nonce: str, mesh_source, marker: ShellInput) -> str:
    from .mcp_gateway_shell import build_pc_shell_command, build_pc_shell_user_material

    if (dispatch.get("background") is not True or dispatch.get("kind") != "command"
            or not staged_for(marker, dispatch)):
        raise ValueError("shell input scope changed")
    url = _public_url(request)
    if url is None:
        local = getattr(request.app.state, "pc_shell_input_store", None)
        if local is not None:
            url = await local.callback_url(ref=marker.ref, scope=marker.scope)
    if not valid_shell_input_url(url):
        raise ValueError("shell input callback unavailable")
    expires = int(datetime.fromisoformat(dispatch["expires_at"].replace("Z", "+00:00")).timestamp())
    body = {
        "dispatch_id": dispatch["dispatch_id"], "nonce": nonce,
        "marker": marker.marker(), "expires": expires,
    }
    body["proof"] = mesh_source.shell_input_token(_claim(body))
    script = shell_input_script(url, body, marker.digest)
    wrapper = {"shell": "powershell", "command": script}
    if dispatch["user_mode"]:
        return build_pc_shell_user_material(wrapper)
    return build_pc_shell_command(wrapper, output_shell=marker.shell,
                                  capture_progress=dispatch.get("shell_detached") is True)


def _valid_fetch(body, mesh_source) -> ShellInput | None:
    if not isinstance(body, dict):
        return None
    dispatch, nonce, proof, expires = (body[key] for key in ("dispatch_id", "nonce", "proof", "expires"))
    if (not isinstance(dispatch, str) or not _DISPATCH.fullmatch(dispatch)
            or not isinstance(nonce, str) or not _REF.fullmatch(nonce)
            or not isinstance(proof, str) or not _DIGEST.fullmatch(proof)
            or type(expires) is not int or expires <= time.time()):
        return None
    if not hmac.compare_digest(mesh_source.shell_input_token(_claim(body)), proof):
        return None
    return shell_input_ref(body["marker"])


async def fetch_shell_input(request: Request) -> Response:
    mesh_source = _channel_source(request)
    if mesh_source is None:
        return _error(404, "not_found")
    body = await _read_body(request, _FETCH_KEYS, limit=2048)
    marker = _valid_fetch(body, mesh_source)
    if marker is None:
        return _error(404, "not_found")
    store = request.app.state.history_store
    dispatch_id = body["dispatch_id"]
    try:
        nonce_sha256 = hashlib.sha256(body["nonce"].encode("ascii")).hexdigest()
        lease = await store.renew_oracle_mesh_claim(dispatch_id=dispatch_id, nonce_sha256=nonce_sha256)
        if not lease or await store.oracle_mesh_dispatch_cancellation(dispatch_id=dispatch_id):
            return _error(404, "not_found")
        material = await request.app.state.queue_client.call(
            "take_shell_input", ref=marker.ref, scope=marker.scope,
            dispatch_id=dispatch_id, nonce_sha256=nonce_sha256,
        )
    except Exception:
        return _error(503, "pc_shell_input_unavailable")
    if not isinstance(material, str):
        return _error(404, "pc_shell_input_expired")
    data = material.encode("utf-8")
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), marker.digest):
        return _error(404, "not_found")
    return Response(data, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


def shell_input_script(url: str, body: dict, digest: str) -> str:
    # The only literal values here are a server URL, a signed claim and a digest.
    return _script((
        "$url=" + ps_literal(url),
        "$fetch=" + ps_literal(json.dumps(body, separators=(",", ":"))),
    ), digest, _FETCH_MATERIAL)


def helper_shell_input_material(digest: str) -> str:
    """The same launch for a PC helper that has the material already: it is read from that helper's file."""
    from .mcp_gateway_shell import build_pc_shell_user_material

    return build_pc_shell_user_material({"shell": "powershell", "command": _script(
        ("$kept=" + ps_literal(INPUT_FILE_MARK),), digest, _READ_KEPT_MATERIAL)})


def _script(source: tuple[str, ...], digest: str, material: str) -> str:
    candidates = []
    for hive, key in GIT_BASH_REGISTRY_KEYS:
        registry_path = ps_literal(hive + ":\\" + key)
        candidates.append(
            f"(Get-ItemProperty -LiteralPath {registry_path} "
            "-Name InstallPath -ErrorAction SilentlyContinue | ForEach-Object "
            "{ Join-Path $_.InstallPath 'bin/bash.exe' })"
        )
    for relative in GIT_BASH_PATH_RELATIVES:
        candidates.append(
            f"$(if($git){{ [IO.Path]::GetFullPath((Join-Path ([IO.Path]::GetDirectoryName($git)) "
            f"{ps_literal(relative)})) }})"
        )
    candidates.extend(f"[Environment]::ExpandEnvironmentVariables({ps_literal(candidate)})"
                      for candidate in GIT_BASH_CANDIDATES)
    return "\n".join((
        *source,
        "$digest=" + ps_literal(digest),
        "$git=(Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source",
        "$gitBash=@(" + ";".join(candidates) + ")",
        _OPEN_SCRIPT + material + _RUN_SCRIPT,
    ))


_OPEN_SCRIPT = r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$folder=$null; $file=$null
try {
  $utf8=New-Object Text.UTF8Encoding $false
"""
#: Where $raw, the material's bytes, comes from: one fetch, or the helper's file, read once.
_FETCH_MATERIAL = r"""  $request=[Net.WebRequest]::Create($url)
  $request.Method='POST'
  $request.ContentType='application/json'
  $request.AllowAutoRedirect=$false
  $wire=$utf8.GetBytes($fetch)
  $request.ContentLength=$wire.Length
  $sending=$request.GetRequestStream()
  try { $sending.Write($wire,0,$wire.Length) } finally { $sending.Dispose() }
  $reply=$request.GetResponse()
  $bytes=New-Object IO.MemoryStream
  try {
    $source=$reply.GetResponseStream()
    try { $source.CopyTo($bytes,65536) } finally { $source.Dispose() }
    $raw=$bytes.ToArray()
  } finally { $reply.Dispose(); $bytes.Dispose() }
"""
_READ_KEPT_MATERIAL = r"""  $raw=[IO.File]::ReadAllBytes($kept)
  [IO.File]::Delete($kept)
"""
_RUN_SCRIPT = r"""  $hash=[Security.Cryptography.SHA256]::Create()
  try { $actual=[BitConverter]::ToString($hash.ComputeHash($raw)).Replace('-','') }
  finally { $hash.Dispose() }
  if($actual -ne $digest){ throw 'pc_shell_input_digest_mismatch' }
  $material=ConvertFrom-Json -InputObject $utf8.GetString($raw)

  $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
  $acl=New-Object Security.AccessControl.DirectorySecurity
  $acl.SetAccessRuleProtection($true,$false)
  $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
    $sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')))
  $folder=[IO.Path]::Combine([IO.Path]::GetTempPath(),[IO.Path]::GetRandomFileName())
  [void][IO.Directory]::CreateDirectory($folder,$acl)
  $start=New-Object Diagnostics.ProcessStartInfo
  $start.UseShellExecute=$false
  $start.WorkingDirectory=if($null -ne $material.cwd){ [string]$material.cwd }
    else { (Get-Location).ProviderPath }
  switch($material.shell){
    powershell {
      $file=[IO.Path]::Combine($folder,'command.ps1')
      [IO.File]::WriteAllText($file,[string]$material.command,(New-Object Text.UTF8Encoding $true))
      $start.FileName=[IO.Path]::Combine($PSHOME,'powershell.exe')
      $runner=@'
$ErrorActionPreference='Continue'
$ProgressPreference='SilentlyContinue'
try{[Console]::OutputEncoding=[Text.Encoding]::UTF8}catch{}
. $env:PADIEM_SHELL_INPUT_FILE
$ok=$?
if($null -ne $LASTEXITCODE){exit [int]$LASTEXITCODE}
if(-not $ok){exit 1}
exit 0
'@
      $start.EnvironmentVariables['PADIEM_SHELL_INPUT_FILE']=$file
      $start.Arguments='-NoProfile -NonInteractive -ExecutionPolicy Bypass -OutputFormat Text -EncodedCommand '+
        [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($runner))
    }
    cmd {
      $file=[IO.Path]::Combine($folder,'command.cmd')
      [IO.File]::WriteAllText($file,[string]$material.command,$utf8)
      $start.FileName=[IO.Path]::Combine([Environment]::SystemDirectory,'cmd.exe')
      $start.EnvironmentVariables['PADIEM_SHELL_INPUT_FILE']=$file
      $start.Arguments='/q /d /s /c "chcp 65001>nul && "%PADIEM_SHELL_INPUT_FILE%""'
    }
    bash {
      $start.FileName=$gitBash | Where-Object {
        $_ -and ($_ -notmatch '\\windows\\system32\\') -and
          ([IO.Path]::GetFileName($_) -ieq 'bash.exe') -and (Test-Path -LiteralPath $_ -PathType Leaf)
      } | Select-Object -First 1
      if(-not $start.FileName){ [Console]::Error.WriteLine('shell_unavailable'); exit 127 }
      $file=[IO.Path]::Combine($folder,'command.sh')
      [IO.File]::WriteAllText($file,[string]$material.command,$utf8)
      # Same login environment as the short inline bash (-lc). A profile that
      # reads stdin waits forever on an inherited pipe, so that pipe is closed
      # before the shell starts its work.
      $start.EnvironmentVariables['PADIEM_SHELL_INPUT_FILE']=$file
      $start.RedirectStandardInput=$true
      $start.Arguments='--login "'+$file+'"'
    }
    default {throw 'shell_unavailable'}
  }
  $process=[Diagnostics.Process]::Start($start)
  try {
    if($material.shell -eq 'bash'){ try{$process.StandardInput.Close()}catch{} }
    $process.WaitForExit(); exit $process.ExitCode
  } finally { $process.Dispose() }
} catch {
  $reason=$_.Exception.GetBaseException()
  $code=if($reason -is [ComponentModel.Win32Exception]) { 'windows_error_'+$reason.NativeErrorCode+': ' } else { '' }
  [Console]::Error.WriteLine($code+$reason.Message)
  exit 1
} finally {
  if($file){try{[IO.File]::Delete($file)}catch{}}
  if($folder){try{[IO.Directory]::Delete($folder)}catch{}}
}
"""
