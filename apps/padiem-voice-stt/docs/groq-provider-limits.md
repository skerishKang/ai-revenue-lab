# Groq Whisper fallback — provider limits (verified 2026-12-05)

Scope: Groq Whisper only. Gemini Live and browser speech are unchanged.

| Groq published field | Verified limit | Service decision |
| --- | --- | --- |
| Free max file | 25 MB (decimal) | 25,000,000 bytes direct attachment |
| Developer max file | 100 MB | Unsupported via direct attachment above 25 MB |
| Direct attachment | 25 MB; use URL for larger file | This service uses file only, no URL |
| Minimum audio | 0.01 s | No new lower audio guard |
| Minimum billed audio | 10 s | Billing only |
| Optimized segment | 30 s, 10 s minimum guidance | Chunk policy separately reviewed |
| File formats | flac, mp3, mp4, mpeg, mpga, m4a, ogg, wav, webm | Existing browser formats retained |
| Free Whisper model baseline | 20 RPM, 2K RPD, 7,200 ASH, 28,800 ASD | No new client rate quota |
| Developer catalog | V3 300 RPM/200K ASH; Turbo 400 RPM/400K ASH | Organization limit unknown |
| STT request transport | Groq multipart direct-file cap 25 MB | Binary audio, max 25 MB in every hop; only live-token control uses JSON |
| Max audio duration | No hard maximum published | No invented time-length rejection |

Official references checked on 2026-12-05:
- https://console.groq.com/docs/speech-to-text
- https://console.groq.com/docs/model/whisper-large-v3-turbo
- https://console.groq.com/docs/models
- https://console.groq.com/docs/rate-limits
- https://console.groq.com/docs/errors

Plan determination: configuration contains the Groq secret binding name and
model choices, but no verified Free/Developer subscription fact. This review
does not read the key value. The direct-file 25 MB cap applies regardless of
the 100 MB Developer model-level file allowance for URL-based uploads.

Physical and security protections: bounded binary request streams and
incrementally checked 25 MB, bounded response body, finite provider deadline, and
server-only account/authorization. The finite deadline is not a provider
maximum audio duration. Provider account error text is never echoed.
