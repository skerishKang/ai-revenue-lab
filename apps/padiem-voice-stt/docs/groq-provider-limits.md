# Groq Whisper fallback — provider limits and PADIEM caps (verified 2026-12-06)

Scope: Groq Whisper only. Gemini Live and browser speech carry no PADIEM audio
ceiling; they are described in the last section.

Official references checked on 2026-12-06:
- https://console.groq.com/docs/speech-to-text
- https://console.groq.com/docs/model/whisper-large-v3-turbo
- https://console.groq.com/docs/models

## Official Groq limits

| Groq published field | Verified limit |
| --- | --- |
| Max file size — Free tier | 25 MB (decimal) |
| Max file size — Developer tier | 100 MB |
| Max direct attachment (`file`) | 25 MB; larger files must use `url` |
| Minimum audio length | 0.01 s |
| Minimum billed audio | 10 s |
| Supported formats | flac, mp3, mp4, mpeg, mpga, m4a, ogg, wav, webm |
| Max audio duration | No absolute maximum published; Groq recommends chunking |
| Optimized segment | 30 s segments, minimum 10 s guidance |

The service uploads the file directly and never uses the `url` parameter, so the
25 MB attachment ceiling applies to both tiers. The 100 MB Developer allowance
needs the URL path and is not used here.

## PADIEM caps after the #9225 alignment

`#9442` already applied the direction on `main`: recorded audio 3 MiB → 25 MB,
the 5 MiB JSON request envelope was retired with the signed binary transport, and
the fallback chunk 20 s → 30 s. The rows below record the current state; no
audio bound here is narrower than the official Groq limit.

| Location | Before #9225 | Class (#9223) | Groq official basis | Current value | Reason |
| --- | --- | --- | --- | --- | --- |
| `voice_stt_contract.MAX_AUDIO_BYTES` | 3 MiB | 3 receiving-side | 25 MB direct attachment | 25,000,000 bytes | Matches the provider ceiling exactly, not a PADIEM preference |
| `voice_stt_contract.MAX_REQUEST_BYTES` | 5 MiB JSON envelope | 3 receiving-side | none published for JSON; base64 envelope retired | removed | The signed binary transport has no base64 4/3 expansion to bound |
| `voice_stt_contract.GROQ_REQUEST_TIMEOUT_MS` | 25 s | 4 physical | no provider request timeout published | 25,000 ms | A stalled provider must not pin a Worker request |
| `voice_stt_contract.LIVE_TOKEN_REQUEST_TIMEOUT_MS` | 8 s | 4 physical | Gemini token path, not Groq | 8,000 ms | A delayed token provider must not hold the browser |
| `voice_stt_contract.GROQ_MAX_CHUNK_MS` | 20 s | 3 provider guidance | 30 s optimized segment | 30,000 ms | Uses Groq's published segment guidance |
| `voice_stt_contract.MAX_UPSTREAM_RESPONSE_BYTES` | 256 KiB | 4 physical | a transcript is small JSON | 256 KiB | A large provider body is a malfunction or hostile |
| `worker.LIVE_TOKEN_MAX_BYTES` | 8 KiB | 4 physical | non-audio JSON only | 8 KiB | The token request carries no recording |
| `voice_stt_caller_auth._MAX_OPAQUE_CHARS` / `_MAX_GRANTS`, `MAX_RESERVATION_UNITS`, `_MAX_SESSION_ID` | unchanged | 1 security / 3 engine ceiling | none | unchanged | Input-shape and reservation bounds, not speech limits |

Boundary evidence: the 25,000,000-byte exact/+1 cases are exercised in
`tests/test_voice_stt_worker_dispatch.py` and
`apps/padiem-chat/tests/test_9225_groq_voice_limits.py`; the live-token 8 KiB
bound and its separation from the audio ceiling in the same suites.

## Memory arithmetic for the 25 MB ceiling

Cloudflare's published Worker limit is 128 MB per isolate. The binary transport
(`#9442`) removed the base64 copies, so the calculated peak is:

| Hop | Peak buffers |
| --- | --- |
| Chat public route | 25,000,000 bytes received once, HMAC computed over the same bytes |
| Chat → private Worker | the same bytes forwarded over the Service Binding |
| STT Worker read | JS `Uint8Array` chunks retained (25 MB in the JS heap, no Python join) |
| STT Worker provider body | one JS `Blob` referencing those parts; multipart headers add ~1 KiB |
| Total calculated | ~25 MB + small envelope, versus 108.3 MB for the retired base64 path |

The earlier base64 pipeline (33.3 MB data URL + 25 MB decoded + 25 MB multipart +
25 MB copy) did not fit the 128 MB budget with a second concurrent request. With
binary parts, two simultaneous 25 MB uploads stay around 50 MB of audio. This is
a calculation from the allocation shapes in the source, not a measured peak RSS;
the 30 s fallback chunk keeps ordinary uploads near 1 MB.

## Gemini Live and browser speech

Neither path carries a PADIEM audio ceiling:

- **Gemini Live** streams microphone frames to the relay; this Worker only mints
  an 8 s-bounded, model-locked ephemeral token. The 8 KiB bound is the small
  token request body, not an audio limit.
- **Browser speech** is processed by the user's browser; no recording reaches
  this Worker on that path.

The physical guards that remain (finite token deadline, 256 KiB response body,
security input-shape bounds) are not speech-duration limits and are listed with
their `tier-limit-keep` reasons at the definition.
