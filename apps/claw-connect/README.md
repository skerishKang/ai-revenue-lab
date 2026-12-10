# PADIEM Connector

PADIEM Connector is the Windows PC connection program for PADIEM products.
The supervised local execution runtime is **PADIEM Agent**.

Official CLI: `padiem-connector` (Node wrapper) or `python -m padiem_connector`
(Python). Former `claw-connect` and `python -m claw_connect` are compatibility
aliases that run the **same** product and preserve device identity.

## Windows installation

Run `install.ps1` in a reviewed release directory. The Start Menu shortcut
is **PADIEM Connector**. `-Autostart` is refused without a real committed
device credential. The installer does not require administrator privileges and
never creates a second Resident, account or Broker.

Normal installation now requests an immediate launch of the visible system
tray, even before server enrollment has been authorized. It stays UNREGISTERED
until the existing Identity/Broker registration is verified and never declares
a PC online just because the installer started a process. Only after a valid,
durable device binding is committed can the existing Windows logon autostart
default activate. The tray lets the user turn autostart ON or OFF; durable OFF
remains effective across reboots, app updates and reinstalls. Exit remains
accessible from the tray. This source change does not itself implement the
web-session-to-native automatic account handoff or a standalone Windows EXE.

The optional user-session helper keeps minimal job receipts in
`%LOCALAPPDATA%\Padiem\helper-jobs`; terminal receipts are removed after seven days.

The existing `kagent` Python import name, Windows Run key, mutex, profile
directory and DPAPI credential binding are intentionally **not renamed**.
Brand changes are not permission to rekey a device or bypass authorization.

Live enrollment remains disabled until the protected TLS/WSS gateway and a
reviewed real-device release have been validated. Contract/mock tests alone do
not demonstrate a production connection.

## Android phone (Termux, stage 1)

The phone lane runs the same direct door as the Windows helper, in the
foreground, while Termux stays open — no tray, no autostart; closing it makes
the phone offline. It accepts structured file jobs only (search, list, read,
and move/rename after the Chat-side confirmation) inside the folders you
allow. Shell, browser, write and delete jobs are refused.

1. Install Python and the one crypto dependency Termux needs:

   ```sh
   pkg install python
   python -m pip install cryptography
   ```

2. Grant shared-storage access once, so `~/storage/shared/...` exists:

   ```sh
   termux-setup-storage
   ```

3. Copy this `apps/claw-connect` folder to the phone (for example with
   `git clone`), then create the state folder and start the connector with
   the one-time pairing code and install token shown in Chat:

   ```sh
   cd ai-revenue-lab/apps/claw-connect
   mkdir -p ~/.local/share/padiem/phone
   python -m claw_connect.phone_connector --code <code> --install-token <token>
   ```

   The first run claims the device key through the existing pairing flow and
   stores it in a user-only file (folder `0700`, file `0600`, never printed).
   Later runs need neither flag. Stop with Ctrl-C.

Allowed folders default to Termux shared `Download`, `Pictures` and
`Documents`. Override with `--allowed-dir <folder>` (repeatable) or the
`PADIEM_PHONE_ALLOWED_DIRS` environment variable (OS path separator). A move
runs only inside those folders, only after confirmation, and leaves a record
you can undo from. The door/report origins are read from
`~/.local/share/padiem/phone/helper-direct.json` when present; without that
file the connector reports its state and exits instead of guessing a server.

## Agent availability check (read-only)

Run `python -m padiem_connector doctor` (or `padiem-connector doctor`).
It checks the pinned PADIEM Agent source root without launching the Agent,
creating device identity, reading credentials, enabling autostart or contacting
Cloudflare. A nonzero exit means that the Agent source is not ready.

Install against an existing, trusted Agent source with `install.ps1 -AgentSrc
<full path to apps/korean-ai-code-agent/src>`. The older `-ResidentSrc` option
remains accepted. A caller-supplied path must contain the canonical `kagent`
Resident, pairing and protected-storage modules; otherwise the installer
refuses before modifying the existing installation. Without an explicit pin,
the diagnostic reports whether the interpreter already has the canonical
Agent source installed. A successful Connector install alone is **not** a
claim that the Agent or production Broker is connected.

Upgrade/uninstall retains the legacy `claw_connect` command when removing an
old installation that has no `padiem_connector` Python entrypoint yet.


## Source-only WSS socket implementation (#4139)

Review code: claw_connect.review_wss_transport. It constructs a genuine
websockets 17.2 asyncio client with verified OS CA and DNS hostname (TLS >=
1.2), fixed outbound wss://chat.padiem.net/api/claw/connector/gateway/session,
no auto-redirects (even same host), no ambient proxy or browser headers, no
frame logging, no automatic replay and bounded message sizes. Its isolated
test dependency is in requirements-wss-review.txt. The hosted Windows
contract CI installs that pinned review dependency and tests the hardening
without opening any real socket.

Normal user installation intentionally does NOT bundle a networking library
or activate this adapter. The default CLI, login, enrollment, tray and
autostart continue to fail closed and are NOT made production-live by this
source-only change. The Cloudflare Worker must independently prove trusted
ingress and the PADIEM operator must verify identity/Broker consent and
two-PC restart tests before production release.


## Browser -> installed Connector (no credentials in URLs)

The installed per-user Windows handler supports only the exact
padiem-connector://start link. It launches the existing tray without a new
account login or second runtime. Browser ownership, tenant, pairing_code and
cookies are NOT serialized into any OS command line. Other URI forms
including query/fragment fail closed. The protocol registration is HKCU-only,
refuses existing foreign handlers and removes only its exact owned command.

The existing B54 owner page shows a simple Connector launch action; advanced
manual enrollment repair is collapsed. Opening the tray is NOT pairing:
signed web session to canonical Broker device enrollment, WSS, and DPAPI ACK
remain separate and are not authorized by this link. B66 customer permissions
are never inherited from a B54 session.
