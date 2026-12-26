"""The queue owns device credential issuance, scope, rotation and replay state."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import secrets

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.pc_device_key_wire import (
    CONNECT_SIGNATURE_DOMAIN, JOBS_SIGNATURE_DOMAIN, KEY_WRAP_CONTEXT, STATUS_SIGNATURE_DOMAIN,
    connect_message, hex_32_bytes, jobs_message, report_message, status_message, valid_report_proof,
)
from app.pc_device_pairing_store import (
    _STATE_CANDIDATE, _hash, _mesh_node_id, _root_row, _stamp, normalize_root_path,
    tag_from_agent_name,
)

ROTATION_GRACE_SECONDS = 300  # tier-limit-keep: 1 old signing key may finish reports briefly
PHONE_CANDIDATE_LIMIT = 8  # tier-limit-keep: 3 받는 쪽 한계 - 휴대폰이 한 번에 보고하는 승인 후보 폴더 수
REPORT_SKEW_SECONDS = 120  # tier-limit-keep: 1 bounded signature freshness and replay lifetime
FAILURE_WINDOW_SECONDS = 600  # tier-limit-keep: 6 per-source authentication failure window
FAILURE_LIMIT = 10  # tier-limit-keep: 6 per-source authentication failures per surface

_FRESH_PAIRING = """
    FROM pc_pairing_codes AS c
    JOIN pc_install_tokens AS t ON t.code_id=c.code_id AND t.user_id=c.user_id
    WHERE c.code_sha256=? AND t.token_sha256=?
      AND c.expires_at>? AND t.expires_at>? AND t.revoked_at IS NULL
      AND c.state IN ('pending', 'claimed') AND c.device_key_issued_at IS NULL
"""


def _seal_device_key(wrap_public: str) -> tuple[str, dict[str, str]]:
    recipient = X25519PublicKey.from_public_bytes(bytes.fromhex(wrap_public))
    ephemeral = X25519PrivateKey.generate()
    sender_public = ephemeral.public_key().public_bytes_raw()
    wrap_key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                   info=KEY_WRAP_CONTEXT).derive(ephemeral.exchange(recipient))
    device_key = Ed25519PrivateKey.generate()
    public_sha256 = hashlib.sha256(device_key.public_key().public_bytes_raw()).hexdigest()
    nonce = secrets.token_bytes(12)
    aad = KEY_WRAP_CONTEXT + sender_public + recipient.public_bytes_raw()
    ciphertext = AESGCM(wrap_key).encrypt(nonce, device_key.private_bytes_raw(), aad)
    return public_sha256, {
        "version": "1",
        "ephemeral_public": sender_public.hex(),
        "nonce": nonce.hex(),
        "ciphertext": ciphertext.hex(),
    }


def _valid_signature(public: str, signature: str, message: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public)).verify(
            bytes.fromhex(signature), message,
        )
    except (InvalidSignature, ValueError):
        return False
    return True


def _phone_candidates(shares):
    """The phone's reported folders that may become approval candidates.

    Absolute, traversal-free paths only, deduplicated in report order.
    ``None`` means the report itself was malformed (not a list, or over the
    cap after filtering) and the registration is refused.
    """
    if shares is None:
        return []
    if not isinstance(shares, list):
        return None
    found: list[str] = []
    seen: set[str] = set()
    for entry in shares:
        if not isinstance(entry, str):
            continue
        normalized = normalize_root_path(entry)
        if normalized is None or not normalized.startswith("/") or normalized.startswith("//"):
            continue
        if ".." in normalized.split("/"):
            continue
        if normalized not in seen:
            seen.add(normalized)
            found.append(normalized)
    return found if len(found) <= PHONE_CANDIDATE_LIMIT else None


class PcDeviceKeyStore:
    def __init__(self, db, *, now=None):
        self.db = db
        self._now = now or (lambda: datetime.now(timezone.utc))
        #: When each link's helper last asked for work or reported on it, by this server's clock.
        self.last_working: dict[str, int] = {}

    def note_working(self, link_id: str, epoch: int) -> None:
        self.last_working[link_id] = max(epoch, self.last_working.get(link_id, 0))

    async def observe_pairing(self, *, agent_name, mesh_node_id, now):
        """Remember the trusted Mesh observation, with the existing owner and node pair."""
        tag = tag_from_agent_name(agent_name)
        if tag is None:
            return
        # The original link code is replaced on a re-pair after revoke. A beat
        # carrying a code from before that grant can never make it eligible again.
        await self.db.prepare("""
            UPDATE pc_pairing_codes AS c SET device_key_observed_link_id=(
                SELECT l.link_id FROM pc_device_links AS l
                LEFT JOIN pc_pairing_codes AS original ON original.code_id=l.pairing_code_id
                WHERE l.user_id=c.user_id AND l.mesh_node_id=c.mesh_node_id
                  AND l.state='active' AND l.paused_at IS NULL AND l.device_keys_disabled=0
                  AND (c.code_id=l.pairing_code_id
                       OR c.claimed_at > COALESCE(original.claimed_at, l.created_at))
            )
            WHERE c.tag_sha256=? AND c.mesh_node_id=? AND c.state='claimed' AND c.expires_at>?
              AND c.device_key_observed_link_id IS NULL AND c.device_key_issued_at IS NULL
        """).bind(_hash(tag), _mesh_node_id(mesh_node_id), _stamp(now)).run()

    async def block_account(self, user_id: str) -> None:
        """Stop new auth before the account's pending report files are drained."""
        await self.db.batch([
            self.db.prepare(
                "UPDATE pc_device_links SET device_keys_disabled=1 WHERE user_id=?"
            ).bind(user_id),
            self.db.prepare(
                "DELETE FROM pc_device_keys WHERE link_id IN "
                "(SELECT link_id FROM pc_device_links WHERE user_id=?)"
            ).bind(user_id),
        ])

    async def _retry_after(self, surface: str, source: str, epoch: int) -> int:
        window = epoch - epoch % FAILURE_WINDOW_SECONDS
        row = await self.db.prepare(
            "SELECT 1 FROM pc_device_key_failures "
            "WHERE window_start=? AND source_sha256=? AND surface=? AND failure_count>=?"
        ).bind(window, source, surface, FAILURE_LIMIT).first()
        return window + FAILURE_WINDOW_SECONDS - epoch if row else 0

    async def _record_failure(self, surface: str, source: str, epoch: int) -> None:
        window = epoch - epoch % FAILURE_WINDOW_SECONDS
        await self.db.batch([
            self.db.prepare(
                "DELETE FROM pc_device_key_failures WHERE window_start<?"
            ).bind(window),
            self.db.prepare(
                "INSERT INTO pc_device_key_failures(window_start,source_sha256,surface,failure_count) "
                "VALUES (?,?,?,1) ON CONFLICT(window_start,source_sha256,surface) "
                "DO UPDATE SET failure_count=failure_count+1 WHERE failure_count<?"
            ).bind(window, source, surface, FAILURE_LIMIT),
        ])

    async def register(self, *, code, install_token, registration, claim_user_id=None):
        """Redeem a fresh observed pairing once and return only a sealed signing key."""
        if not isinstance(registration, dict) or set(registration) not in (
                {"wrap_public", "source_sha256"},
                {"wrap_public", "source_sha256", "device_kind"},
                {"wrap_public", "source_sha256", "device_kind", "shares"}):
            return {"outcome": "unknown"}
        # #9758: only the phone word renames the link; every other value
        # keeps the PC kind the link already carries.
        phone_kind = registration.get("device_kind") == "phone"
        wrap_public = registration["wrap_public"]
        source = registration["source_sha256"]
        if not hex_32_bytes(source):
            return {"outcome": "unknown"}
        now = self._now()
        epoch, stamp = int(now.timestamp()), _stamp(now)
        retry_after = await self._retry_after("registration", source, epoch)
        if retry_after:
            return {"outcome": "throttled", "retry_after": retry_after}
        if not (isinstance(code, str) and isinstance(install_token, str) and hex_32_bytes(wrap_public)):
            await self._record_failure("registration", source, epoch)
            return {"outcome": "unknown"}
        proof = (_hash(code), _hash(install_token), stamp, stamp)
        pairing = await self.db.prepare(
            "SELECT c.code_id, c.user_id, c.device_key_observed_link_id " + _FRESH_PAIRING
        ).bind(*proof).first()
        if pairing is None or (claim_user_id is not None and pairing["user_id"] != claim_user_id):
            await self._record_failure("registration", source, epoch)
            return {"outcome": "unknown"}
        if phone_kind:
            return await self._register_phone(
                pairing=pairing, wrap_public=wrap_public, source=source,
                epoch=epoch, stamp=stamp, proof=proof, shares=registration.get("shares"))
        if pairing["device_key_observed_link_id"] is None:
            return {"outcome": "pending"}
        try:
            fingerprint, sealed = _seal_device_key(wrap_public)
        except ValueError:
            await self._record_failure("registration", source, epoch)
            return {"outcome": "unknown"}

        # Repeat the eligibility check in the write. Both generations and the
        # consumed code commit together, including under concurrent registration.
        insert = self.db.prepare("""
            INSERT INTO pc_device_keys(link_id, current_sha256, paired_at)
            SELECT c.device_key_observed_link_id, ?, c.claimed_at
        """ + _FRESH_PAIRING + """
            AND c.state='claimed' AND EXISTS (
                SELECT 1 FROM pc_device_links AS l
                WHERE l.link_id=c.device_key_observed_link_id
                  AND l.user_id=c.user_id AND l.mesh_node_id=c.mesh_node_id
                  AND l.state='active' AND l.paused_at IS NULL AND l.device_keys_disabled=0
            )
            ON CONFLICT(link_id) DO UPDATE SET
                previous_sha256=pc_device_keys.current_sha256,
                previous_until=?,
                current_sha256=excluded.current_sha256,
                paired_at=excluded.paired_at
            WHERE excluded.paired_at > pc_device_keys.paired_at
            RETURNING link_id
        """).bind(fingerprint, *proof, epoch + ROTATION_GRACE_SECONDS)
        consumed = self.db.prepare("""
            UPDATE pc_pairing_codes SET device_key_issued_at=?
            WHERE code_id=? AND device_key_issued_at IS NULL
              AND EXISTS (
                  SELECT 1 FROM pc_device_keys
                  WHERE link_id=pc_pairing_codes.device_key_observed_link_id AND current_sha256=?
              )
        """).bind(stamp, pairing["code_id"], fingerprint)
        statements = [insert, consumed]
        if phone_kind:
            statements.append(self.db.prepare("""
                UPDATE pc_device_links SET device_kind='phone'
                WHERE link_id=? AND state='active'
            """).bind(pairing["device_key_observed_link_id"]))
        written, _ = await self.db.batch(statements)
        if not written["results"]:
            return {"outcome": "unknown"}
        # #9124 (owner decision): the issuance names the PC the key belongs to, exactly as the
        # link stores it, so the helper's connect and take bodies match the link letter for letter.
        link = await self.db.prepare(
            "SELECT mesh_node_id FROM pc_device_links WHERE link_id=?"
        ).bind(written["results"][0]["link_id"]).first()
        return {"outcome": "issued", "device_key": sealed,
                "node": link["mesh_node_id"] if link is not None else None}

    async def _register_phone(self, *, pairing, wrap_public, source, epoch, stamp, proof, shares):
        """#9758: issue a phone key against a link this call creates pending.

        The caller already proved the fresh pairing (one-time code, install
        token, unexpired). The node id is derived here from the wrap key the
        caller presented - never from a client-supplied value - and the link
        starts pending_verification with no folders granted: the first
        signed connect promotes it, and the owner approves folders after
        that. A second registration from the same wrap key reuses the same
        pending (or active) link and rotates its key instead of minting a
        second row; a revoked link is never resurrected.

        ``shares`` are the folders the phone reports seeing. Only absolute,
        traversal-free paths inside the cap are seeded, as candidates that
        grant nothing until the owner opens them.
        """
        candidates = _phone_candidates(shares)
        if candidates is None:
            await self._record_failure("registration", source, epoch)
            return {"outcome": "unknown"}
        try:
            fingerprint, sealed = _seal_device_key(wrap_public)
        except ValueError:
            await self._record_failure("registration", source, epoch)
            return {"outcome": "unknown"}
        wrap_fingerprint = hashlib.sha256(bytes.fromhex(wrap_public)).hexdigest()
        node = "phone-" + wrap_fingerprint
        owner, code_id = pairing["user_id"], pairing["code_id"]
        existing = await self.db.prepare(
            "SELECT link_id, state, roots_json FROM pc_device_links "
            "WHERE user_id=? AND mesh_node_id=?"
        ).bind(owner, node).first()
        if existing is not None and existing["state"] == "revoked":
            await self._record_failure("registration", source, epoch)
            return {"outcome": "unknown"}
        candidate_rows = [
            _root_row(path, stamp, state=_STATE_CANDIDATE) for path in candidates
        ]
        statements = []
        if existing is None:
            link_id = "pclink_" + secrets.token_hex(16)
            statements.append(self.db.prepare("""
                INSERT INTO pc_device_links(
                    link_id, user_id, mesh_node_id, label, state, roots_json,
                    pairing_code_id, created_at, updated_at, revoked_at, device_kind)
                SELECT ?, ?, ?, NULL, 'pending_verification', ?, ?, ?, ?, NULL, 'phone'
            """ + _FRESH_PAIRING + """
                AND c.state='pending' RETURNING link_id
            """).bind(link_id, owner, node,
                      json.dumps(candidate_rows, ensure_ascii=False, separators=(",", ":")),
                      code_id, stamp, stamp, *proof))
        else:
            link_id = existing["link_id"]
            try:
                kept = [
                    row for row in json.loads(existing["roots_json"] or "[]")
                    if isinstance(row, dict) and row.get("state") != _STATE_CANDIDATE
                ]
            except (TypeError, ValueError):
                await self._record_failure("registration", source, epoch)
                return {"outcome": "unknown"}
            kept_paths = {row.get("path") for row in kept}
            merged = kept + [row for row in candidate_rows if row["path"] not in kept_paths]
            statements.append(self.db.prepare("""
                UPDATE pc_device_links SET roots_json=?, updated_at=?
                WHERE link_id=? AND user_id=? AND mesh_node_id=?
                  AND state IN ('pending_verification', 'active')
                  AND device_kind='phone' AND paused_at IS NULL
                  AND device_keys_disabled=0
                RETURNING link_id
            """).bind(json.dumps(merged, ensure_ascii=False, separators=(",", ":")),
                     stamp, link_id, owner, node))
        statements.append(self.db.prepare("""
            INSERT INTO pc_device_keys(link_id, current_sha256, paired_at)
            SELECT ?, ?, ?
            FROM pc_pairing_codes AS c
            JOIN pc_install_tokens AS t ON t.code_id=c.code_id AND t.user_id=c.user_id
            WHERE c.code_id=? AND t.token_sha256=? AND c.expires_at>? AND t.expires_at>?
              AND t.revoked_at IS NULL AND c.state='pending' AND c.device_key_issued_at IS NULL
              AND EXISTS (
                  SELECT 1 FROM pc_device_links AS l
                  WHERE l.link_id=? AND l.user_id=? AND l.mesh_node_id=?
                    AND l.state IN ('pending_verification', 'active')
                    AND l.device_kind='phone' AND l.paused_at IS NULL
                    AND l.device_keys_disabled=0
              )
            ON CONFLICT(link_id) DO UPDATE SET
                previous_sha256=pc_device_keys.current_sha256,
                previous_until=?,
                current_sha256=excluded.current_sha256,
                paired_at=excluded.paired_at
            WHERE excluded.paired_at >= pc_device_keys.paired_at
            RETURNING link_id
        """).bind(link_id, fingerprint, epoch, code_id, proof[1], stamp, stamp,
                  link_id, owner, node, epoch + ROTATION_GRACE_SECONDS))
        statements.append(self.db.prepare("""
            UPDATE pc_pairing_codes SET state='claimed', mesh_node_id=?,
                claimed_at=COALESCE(claimed_at, ?), device_key_issued_at=?
            WHERE code_id=? AND state='pending' AND device_key_issued_at IS NULL
              AND EXISTS (
                  SELECT 1 FROM pc_device_keys
                  WHERE link_id=? AND current_sha256=?
              )
        """).bind(node, stamp, stamp, code_id, link_id, fingerprint))
        written = (await self.db.batch(statements))[0]
        if not written["results"]:
            await self._record_failure("registration", source, epoch)
            return {"outcome": "unknown"}
        return {"outcome": "issued", "device_key": sealed, "node": node}

    async def authorize_report(self, *, dispatch_id, seq, body_sha256, device_proof):
        """Consume one signed report nonce within the active link and dispatch scope."""
        if not isinstance(device_proof, dict) or set(device_proof) != {
            "public", "sent_at", "nonce", "signature", "source_sha256",
        }:
            return {"outcome": "unknown"}
        public = device_proof["public"]
        sent_at = device_proof["sent_at"]
        nonce = device_proof["nonce"]
        signature = device_proof["signature"]
        source = device_proof["source_sha256"]
        if not hex_32_bytes(source) or not valid_report_proof(public, sent_at, nonce, signature):
            return {"outcome": "unknown"}
        epoch = int(self._now().timestamp())
        retry_after = await self._retry_after("report", source, epoch)
        if retry_after:
            return {"outcome": "throttled", "retry_after": retry_after}
        timestamp = int(sent_at)
        if abs(epoch - timestamp) > REPORT_SKEW_SECONDS or not _valid_signature(
            public, signature, report_message(dispatch_id, seq, sent_at, nonce, body_sha256),
        ):
            await self._record_failure("report", source, epoch)
            return {"outcome": "unknown"}

        fingerprint = hashlib.sha256(bytes.fromhex(public)).hexdigest()
        nonce_sha256 = _hash(fingerprint + nonce)
        # The signed job's owner and actual target are from the queue. The
        # caller supplies neither. The insert and the live-scope check are one write.
        # #105: a console-mode job only while its claim is this link's own helper attempt
        # (a browser or screen step that helper took); any other console-mode job is never reported.
        cleanup = self.db.prepare(
            "DELETE FROM pc_device_key_nonces WHERE expires_at<?"
        ).bind(epoch)
        consume = self.db.prepare("""
            INSERT INTO pc_device_key_nonces(nonce_sha256, link_id, expires_at)
            SELECT ?, l.link_id, ?
            FROM oracle_mesh_dispatch AS d
            JOIN pc_device_links AS l ON l.user_id=d.user_id AND l.mesh_node_id=d.node_ref
            JOIN pc_device_keys AS k ON k.link_id=l.link_id
            WHERE d.dispatch_id=? AND d.kind IN ('command', 'read', 'desktop') AND d.nonce_sha256 IS NOT NULL
              AND (d.user_mode=1 OR EXISTS (
                  SELECT 1 FROM queue_helper_jobs AS h WHERE h.dispatch_id=d.dispatch_id
                    AND h.link_id=l.link_id AND h.nonce_sha256=d.nonce_sha256))
              AND l.state='active' AND l.paused_at IS NULL AND l.device_keys_disabled=0
              AND (k.current_sha256=? OR (k.previous_sha256=? AND k.previous_until>?))
            ON CONFLICT(nonce_sha256) DO NOTHING RETURNING link_id
        """).bind(nonce_sha256, timestamp + REPORT_SKEW_SECONDS,
                  dispatch_id, fingerprint, fingerprint, epoch)
        _, written = await self.db.batch([cleanup, consume])
        if not written["results"]:
            await self._record_failure("report", source, epoch)
            return {"outcome": "unknown"}
        self.note_working(written["results"][0]["link_id"], epoch)
        return {"outcome": "verified"}

    async def authorize_connect(self, *, node, body_sha256, device_proof):
        return await self._authorize_door(
            CONNECT_SIGNATURE_DOMAIN, connect_message,
            node=node, body_sha256=body_sha256, device_proof=device_proof,
            promote_phone=True)

    async def authorize_take(self, *, node, body_sha256, device_proof):
        """The jobs door (#9124 step five): the connect door's check under its own domain."""
        verdict = await self._authorize_door(
            JOBS_SIGNATURE_DOMAIN, jobs_message,
            node=node, body_sha256=body_sha256, device_proof=device_proof)
        if verdict["outcome"] == "verified":
            self.note_working(verdict["link_id"], int(self._now().timestamp()))
        return verdict

    async def authorize_status(self, *, node, body_sha256, device_proof):
        """The status door: the same check under its own domain. It is not an ask for work."""
        return await self._authorize_door(
            STATUS_SIGNATURE_DOMAIN, status_message,
            node=node, body_sha256=body_sha256, device_proof=device_proof)

    async def _authorize_door(self, domain, message, *, node, body_sha256, device_proof,
                              promote_phone: bool = False) -> dict:
        """Consume one signed door nonce for the link of exactly this PC.

        The helper door (#9124) reuses the report door's checks: the same signature
        verification, the same two-minute freshness and single-use nonce table, the same
        live-link scope (active, not paused, not disabled). Two things differ on purpose.
        Only the CURRENT key is taken: a rotated key is refused at once, without the
        report door's grace. And the key must belong to the link of the PC the request
        names, so the key of another PC or another account's PC is a refusal.

        The outcome is "verified" or "unknown". An "unknown" carries ``reason`` and
        ``device6`` for the audit line; the caller never repeats them to the requester.
        """
        if not isinstance(device_proof, dict) or set(device_proof) != {
            "public", "sent_at", "nonce", "signature", "source_sha256",
        } or not isinstance(node, str) or not hex_32_bytes(body_sha256):
            return {"outcome": "unknown", "reason": "bad_format"}
        public, sent_at = device_proof["public"], device_proof["sent_at"]
        nonce, signature = device_proof["nonce"], device_proof["signature"]
        if not hex_32_bytes(device_proof["source_sha256"]) or not valid_report_proof(
            public, sent_at, nonce, signature,
        ):
            return {"outcome": "unknown", "reason": "bad_format"}
        epoch = int(self._now().timestamp())
        if abs(epoch - int(sent_at)) > REPORT_SKEW_SECONDS:
            return {"outcome": "unknown", "reason": "stale_time"}
        if not _valid_signature(public, signature, message(sent_at, nonce, body_sha256)):
            return {"outcome": "unknown", "reason": "bad_signature"}

        fingerprint = hashlib.sha256(bytes.fromhex(public)).hexdigest()
        nonce_sha256 = _hash(domain + fingerprint + nonce)
        cleanup = self.db.prepare(
            "DELETE FROM pc_device_key_nonces WHERE expires_at<?"
        ).bind(epoch)
        # #9758: only the connect door may confirm a pending phone link; the
        # jobs door keeps the active-only scope it has always had.
        state_scope = ("(l.state='active' OR (l.state='pending_verification' "
                       "AND l.device_kind='phone'))" if promote_phone else "l.state='active'")
        consume = self.db.prepare("""
            INSERT INTO pc_device_key_nonces(nonce_sha256, link_id, expires_at)
            SELECT ?, l.link_id, ?
            FROM pc_device_keys AS k
            JOIN pc_device_links AS l ON l.link_id=k.link_id
            WHERE l.mesh_node_id=? AND k.current_sha256=?
              AND """ + state_scope + """ AND l.paused_at IS NULL AND l.device_keys_disabled=0
            ON CONFLICT(nonce_sha256) DO NOTHING RETURNING link_id
        """).bind(nonce_sha256, int(sent_at) + REPORT_SKEW_SECONDS, node, fingerprint)
        _, written = await self.db.batch([cleanup, consume])
        if written["results"]:
            link_id = written["results"][0]["link_id"]
            if promote_phone:
                # The first signed connect is the phone's observation: the
                # device just proved it holds the issued key. Promoting is
                # idempotent, so a raced second connect changes nothing.
                await self.db.batch([self.db.prepare("""
                    UPDATE pc_device_links SET state='active', updated_at=?
                    WHERE link_id=? AND state='pending_verification'
                      AND device_kind='phone' AND paused_at IS NULL
                      AND device_keys_disabled=0
                """).bind(_stamp(self._now()), link_id)])
            return {"outcome": "verified", "link_id": link_id}
        reason, device = await self._connect_refusal(fingerprint, node, nonce_sha256)
        return {"outcome": "unknown", "reason": reason, "device_node": device}

    async def _connect_refusal(self, fingerprint, node, nonce_sha256):
        """Which check refused, for the audit line only. Never part of an answer."""
        row = await self.db.prepare("""
            SELECT l.mesh_node_id, l.state, l.paused_at, l.device_keys_disabled,
                   k.current_sha256,
                   (SELECT 1 FROM pc_device_key_nonces WHERE nonce_sha256=?) AS seen
            FROM pc_device_keys AS k JOIN pc_device_links AS l ON l.link_id=k.link_id
            WHERE k.current_sha256=? OR k.previous_sha256=?
        """).bind(nonce_sha256, fingerprint, fingerprint).first()
        if row is None:
            return "unknown_or_revoked_key", None
        if row["current_sha256"] != fingerprint:
            return "rotated_key", row["mesh_node_id"]
        if (row["state"] != "active" or row["paused_at"] is not None
                or row["device_keys_disabled"]):
            return "link_inactive", row["mesh_node_id"]
        if row["mesh_node_id"] != node:
            return "wrong_pc", row["mesh_node_id"]
        return ("replay" if row["seen"] else "refused"), row["mesh_node_id"]
