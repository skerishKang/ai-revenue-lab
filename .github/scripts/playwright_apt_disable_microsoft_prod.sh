#!/usr/bin/env bash
# OS dependency installs (playwright install-deps / --with-deps and the apt
# steps beside them) run apt-get update over every configured source. On
# GitHub-hosted Ubuntu runners the preinstalled Microsoft prod source
# (packages.microsoft.com/ubuntu/<release>/prod) can answer 403, and one
# failing source fails the whole update (exit 100) before any dependency
# installs. Nothing these jobs install comes from that repo (checked against
# its noble package list: the Playwright 1.55 ubuntu24.04 tools/chromium sets
# and ffmpeg, libfaketime, fonts-noto-cjk have no overlap), so disable only
# that source, in this job only. Every other source stays untouched.
set -euo pipefail

apt_root="${PLAYWRIGHT_APT_ROOT:-}"
sudo_cmd="${PLAYWRIGHT_APT_SUDO-sudo}"
priv() {
  if [[ -n "$sudo_cmd" ]]; then
    "$sudo_cmd" "$@"
  else
    "$@"
  fi
}

ms_ere='packages\.microsoft\.com/ubuntu/[^[:space:]")]+/prod'
ms_bre='packages\.microsoft\.com\/ubuntu\/[^[:space:]")]*\/prod'
sources_dir="${apt_root}/etc/apt/sources.list.d"
main_list="${apt_root}/etc/apt/sources.list"
shopt -s nullglob

disabled=0
if [[ -d "$sources_dir" ]]; then
  for f in "$sources_dir"/*.list "$sources_dir"/*.sources; do
    if ! grep -E "$ms_ere" "$f" | grep -Ev '^[[:space:]]*#' | grep -q .; then
      continue
    fi
    if [[ "$f" == *.sources ]] && grep -E '^URIs:' "$f" | grep -Ev "$ms_ere" | grep -q .; then
      # Mixed deb822 file: comment each whole stanza that carries the
      # Microsoft URI (a stanza left without URIs is malformed for apt).
      tmp_file="$(mktemp)"
      priv awk -v pat="$ms_ere" '
        function flush(    n, i, lines) {
          if (buf == "") return
          if (match(buf, pat)) {
            n = split(buf, lines, "\n")
            for (i = 1; i <= n; i++) if (lines[i] != "") print "# disabled-by-playwright-apt " lines[i]
          } else print buf
          buf = ""
        }
        /^$/ { flush(); print; next }
        { buf = (buf == "") ? $0 : buf "\n" $0 }
        END { flush() }
      ' "$f" > "$tmp_file"
      priv mv "$tmp_file" "$f"
    elif [[ "$f" != *.sources ]] && grep -Ev "$ms_ere|^[[:space:]]*(#|$)" "$f" | grep -q .; then
      # Mixed one-line file: comment only the Microsoft lines, keep the rest.
      priv sed -i "/$ms_bre/s/^/# disabled-by-playwright-apt /" "$f"
    else
      # Microsoft-only file: apt ignores names that no longer end in
      # .list/.sources, so moving it aside disables the whole source.
      priv mv "$f" "$f.disabled-by-playwright-apt"
    fi
    disabled=$((disabled + 1))
  done
fi
if [[ -f "$main_list" ]] && grep -Eq "^[^#]*$ms_ere" "$main_list"; then
  priv sed -i "/$ms_bre/s/^/# disabled-by-playwright-apt /" "$main_list"
  disabled=$((disabled + 1))
fi

remaining=''
if [[ -d "$sources_dir" ]]; then
  for f in "$sources_dir"/*.list "$sources_dir"/*.sources; do
    remaining+="$(grep -E "$ms_ere" "$f" | grep -Ev '^[[:space:]]*#' || true)"
  done
fi
if [[ -f "$main_list" ]]; then
  remaining+="$(grep -E "^[^#]*$ms_ere" "$main_list" || true)"
fi
if [[ -n "$remaining" ]]; then
  echo 'PLAYWRIGHT_APT_MS_PROD=FAILED'
  exit 1
fi
if [[ "$disabled" -eq 0 ]]; then
  echo 'PLAYWRIGHT_APT_MS_PROD=ABSENT'
else
  echo "PLAYWRIGHT_APT_MS_PROD=DISABLED sources=${disabled}"
fi
