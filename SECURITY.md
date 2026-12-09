# Security policy

Baymax handles personal health information on the user's own machine. We take both software
vulnerabilities and **safety issues** seriously.

## Reporting

Please **do not open a public issue** for:

- vulnerabilities (for example, path traversal in uploads, XSS in rendered model output, ways to make the
  server reachable beyond localhost), or
- triage failures where a clear emergency phrasing is *not* flagged.

Report these privately through GitHub's **Security → Report a vulnerability** on this repository.
We aim to acknowledge reports within 72 hours.

## Scope and design notes

- The server binds to `127.0.0.1` only. Exposing it on a network is unsupported: there is no authentication.
- Uploaded files are stored under `data/uploads/` with sanitised names. Patient data is stored as plain
  JSON in `data/`. Use FileVault for encryption at rest.
- Model output is HTML-escaped before markdown rendering in the browser.
- Browser speech recognition (the fallback when mlx-whisper is not installed) may send audio to the
  browser vendor. The UI asks for consent before using it.
