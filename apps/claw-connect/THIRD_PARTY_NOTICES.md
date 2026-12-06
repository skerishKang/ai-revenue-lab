# Third-party notices — PADIEM Connector

## Hermes Agent

The batch tool-calling approach in `claw_connect/batch_runner.py` is adapted
from Hermes Agent's programmatic tool execution:
https://github.com/NousResearch/hermes-agent/blob/9a76ac8e4f612c081e12008923893077f10f2ec7/website/docs/user-guide/features/code-execution.md

Background process management design: https://github.com/NousResearch/hermes-agent

MIT License

Copyright (c) 2025 Nous Research

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## Helper 0.4 key signing (#9124)

From helper 0.4 the user helper EXE is built with the following packages, pinned in
`requirements-pc-document-parser-build.txt`, to sign with its per-PC Ed25519 key and to open its
key envelope. Each keeps its own license, published with its source:

- cryptography 50.0.2 — Apache License 2.0 or BSD 3-Clause License, at your option —
  https://github.com/pyca/cryptography
- cffi 2.1.1 — MIT License — https://github.com/python-cffi/cffi
- pycparser 3.12 — BSD 3-Clause License — https://github.com/eliben/pycparser
