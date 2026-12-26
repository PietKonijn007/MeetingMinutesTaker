# Security Assessment — Meeting Minutes Taker

**Last reviewed:** 26 December 2026, at commit `1a76248` (first version: April 2026)
**Scope:** FastAPI backend, SvelteKit frontend, SQLite storage, AI pipeline, MCP server, backups, dependencies
**Threat model:** one user, one computer, server on `127.0.0.1`. The risk rises sharply if the server is reachable from a network.
**Method:** code review of every earlier finding, the security tests, and a lookup of installed package versions in the [OSV](https://osv.dev) database. No penetration test was done.

This is the current assessment. It also covers the findings of the May 2026 audit in [SECURITY_AUDIT.md](../SECURITY_AUDIT.md), which is kept as a record.

---

## Summary

With the default settings, other machines cannot reach the server, and since December 2026 other websites open in the user's browser cannot use it either. No critical finding is open for that setup.

What remains is mostly about **data on disk** and **data sent to AI providers**: the database is not encrypted, the encryption setting covers less than its name suggests, and choosing a local model does not keep everything local.

| Severity | Open | Findings |
|---|---|---|
| Critical | 0 | — |
| High | 5 | C-3 (reopened), H-3, N-1, N-2, D-1 |
| Medium | 9 | C-1, M-3, S-1, N-3, N-4, N-5, N-6, D-2, D-3 |
| Low | 11 | M-1, M-4, M-5, L-2, L-3, S-3, S-4, N-7, N-8, N-9, N-10 |
| **Total** | **25** | 12 of the original 19, and 13 added in this review |

Seven of the original 19 findings are closed: C-2, H-1, H-2, H-4, L-1, M-2 and S-2.

**If the server is exposed to a network without an API key, C-1 is critical.** See [Before exposing the server](#before-exposing-the-server).

### Changed since the previous version

- **C-1** went from critical to medium: an API key can be required, and requests from other websites are refused.
- **C-3** was marked resolved but is not: the encryption key can still end up in `config.yaml`.
- **S-2** is withdrawn: the CVE it cited is about Undici, a Node.js library, not PyYAML.
- Findings from the May audit that were still open, and new ones, are added as **N** (application) and **D** (data and privacy).

---

## What protects the app today

| Area | Protection |
|---|---|
| Network | Listens on `127.0.0.1` unless `mm serve --host` says otherwise |
| Other websites | `RequestGuardMiddleware` refuses unknown host names (400), and cross-site requests that change something or open a WebSocket (403) |
| API key (optional) | With `MM_API_KEY` set, every `/api/*` request needs it, except `/api/health` and file links with a token |
| Audio and attachments | With a key set, a signed token opens one file for 10 minutes, read-only |
| WebSockets | One-time token, valid for 60 seconds |
| Files served | Audio only from the data folder; static files only from the built web app |
| Uploads | Type read from the content, size limit, images decoded as PNG, JPEG or HEIC only |
| Rendering | Markdown is sanitized with DOMPurify, prompt templates run in a Jinja2 sandbox, PDF export loads nothing from outside |
| Search | Bound SQL parameters |
| File permissions | Database, backups, `.env` and recording state are owner-only (`0600`, folders `0700`) |
| AI assistants (MCP) | stdio only, with an optional read-only mode |
| Local processing | Transcription and embeddings always run locally; speaker detection does by default |

---

## High

### C-3: The encryption key can end up in `config.yaml` — reopened

`MM_ENCRYPTION_KEY` overrides the value in `config.yaml`, which is why this was marked resolved. But:

- `GET /api/config` returns `security.encryption_key` and `security.api_key` in plain text, also when they come from the environment.
- The Settings page loads that key and sends it back when anything in the encryption settings changes. `PATCH /api/config` then writes it to `config.yaml`. Confirmed with a dummy key.
- `config/config.yaml` is tracked by git, so the key can be committed and pushed.
- `mm generate-key` tells the user to put the key in `config.yaml`.

No key was found in the committed versions of `config.yaml`.

**Fix:** never return either key from the API, only whether it is set. Store the encryption key like the API key, in `.env`, and refuse to write it to `config.yaml`. Stop tracking `config.yaml` and ship an example file instead.

**Files:** `api/routes/config.py`, `config.py`, `system3/cli.py`, `web/src/routes/settings/+page.svelte`

### H-3: The database is not encrypted, and "encryption at rest" covers little

Encryption is off by default. Turned on, it covers transcript JSON, minutes files and regular database backups. These stay readable:

- the live database, which holds all transcripts, minutes, names, email addresses, voice samples and chats
- recordings, attachments and their extracted text, and notes
- the safety copies made by `mm init` (`pre_init_*`), before migrations (`pre_migration_*`) and before a restore (`.pre_restore`)
- files written before encryption was turned on

**Fix:** state the scope clearly in the app and advise full-disk encryption (FileVault, BitLocker, LUKS), which covers all of this against a lost or stolen computer. SQLCipher would be needed to protect the database itself.

### N-1: Encryption can be on without encrypting anything

With `encryption_enabled: true` and no key, files are written unencrypted without any warning. The user guide leads straight into this: section 12.3 describes a setting, `encryption_key_path`, that does not exist and is ignored. It also says audio is encrypted, which it is not.

**Fix:** refuse to start, or show a clear error, when encryption is on without a valid key. Correct the user guide.

**Files:** `config.py`, `pipeline.py`, `backup.py`, `docs/USER_GUIDE.md`

### N-2: Choosing a local model does not keep everything local

- **Meeting type.** When the type is not chosen by the user and the first guess is uncertain, the first 4,000 characters of the transcript go to Anthropic if `ANTHROPIC_API_KEY` is set, whatever provider is configured.
- **Fallback.** The built-in default for `fallback_provider` is `openai`. If it is not turned off, a failing local model sends the full prompt to OpenAI when a key is present. The `config.yaml` in this repository turns it off.
- **Pasted invites.** Reading a screenshot or invite text always uses Anthropic. A plain attendee list is read locally.

**Workaround:** remove the cloud API keys from `.env` and the environment, and set `fallback_provider: null`.

**Fix:** a `local_only` setting, checked in one place before every outside call.

**Files:** `system2/router.py`, `system2/llm_client.py`, `invite.py`, `config.py`

### D-1: Full transcripts go to cloud providers without masking

With a cloud provider, minutes generation sends the full transcript with speaker names. Nothing is masked first. This is how the app works rather than a defect, but it is the largest flow of confidential data out of the computer. See [Data flow](#data-flow).

**Fix:** N-2's `local_only` setting first. Replacing names with placeholders before the call is an option, but does not hide what is said.

---

## Medium

### C-1: No API key required by default

Without `MM_API_KEY`, any program on the computer can use the whole API. Other websites are refused, and other machines cannot connect while the server listens on `127.0.0.1`. Starting with `--host 0.0.0.0` and no key opens everything to the network, and the server only prints a note about host names.

**Fix:** refuse a non-local `--host` unless an API key is set.

### M-3: Model server addresses are not checked

`base_url` for Ollama and OpenAI-compatible servers accepts any address, and transcripts are sent there. Whoever can change the settings can redirect them.

**Fix:** allow only local addresses unless a host is explicitly listed (proposal P-3).

### S-1: No npm lockfile in the repository

`web/package-lock.json` is ignored by git and the installer runs `npm install`, so each installation can get different versions of indirect dependencies.

**Fix:** commit the lockfile and use `npm ci`.

### N-3: Attachment links are fetched from any address

Adding a link makes the server fetch it and follow redirects, including to `localhost` and the local network. The text is then stored, and sent to the configured AI provider for a summary. The 10 MB limit is checked only after the whole response is in memory.

**Fix:** refuse private and loopback addresses, also after each redirect, and stop reading at the limit.

**File:** `attachments/extractors.py`

### N-4: Deleting a meeting leaves files behind

Deletion removes the database record, voice samples, recording, transcript and minutes. These stay on disk:

- attachments (`delete_meeting_directory` exists but is never called)
- notes in `data/notes` and `data/external_notes`
- earlier transcripts kept by re-transcribing, in `data/transcripts/backup`
- the Obsidian note, when encryption is on, because the encrypted minutes cannot be read for its title
- database backups, until they rotate out

Files are removed normally, not overwritten. On SSDs overwriting is not reliable, so full-disk encryption is the practical answer to recovery.

**Fix:** remove these files with the meeting, as the off-site copy already does.

### N-5: Dependency versions with known vulnerabilities are accepted

`pyproject.toml` sets low minimum versions, and pip keeps an installed version that meets them. An environment installed earlier in 2026 was checked on 26 December 2026: 178 Python and 176 npm packages. The most relevant results:

| Package | Safe from | Relevance here |
|---|---|---|
| brotli | 1.2.1 | **Update first.** Out-of-bounds write while decompressing (CVE-2026-111497). When installed, it decompresses web pages fetched for attachment links. An indirect dependency. |
| starlette | 1.3.1 | Serves every request; form limits can be bypassed |
| python-multipart | 0.0.31 | Reads uploads; slow parsing and unbounded buffering |
| cryptography | 50.0.0 | Used for encryption; the reported issues are in OpenSSL, PKCS#7 and certificate checks, not Fernet |
| sentence-transformers | 5.6.0 | Can run code from a local model folder; the app loads its model by name |
| mcp | 1.30.0 | Reported issues are in the network transports and OAuth; the app uses stdio |
| dompurify | 3.5.0 | Sanitizes minutes; most issues need options the app does not use |
| vite | latest 6.x | Development server only |

Whether each issue can be triggered in this app was judged from the advisory, not tested.

**Fix:** raise the minimum versions, add brotli as a minimum, and turn on Dependabot alerts for the repository (currently off).

### N-6: The off-site copy is mostly readable

When `backup.offsite_dir` is set, recordings, transcripts, minutes, notes and attachments are copied to a cloud-synced folder. API keys are left out. Only what is already encrypted locally is encrypted there, so by default the cloud provider holds everything in readable form. Off by default.

**Fix:** say so where the folder is chosen, and offer to encrypt the copy.

### D-2: No record of what was sent to AI providers

There is no overview of which meeting went to which provider and when.

**Fix:** log time, provider, model, size and meeting for each call, never the content.

### D-3: Voice samples are stored without a consent step

Naming a speaker stores a voice sample to recognise that person later. This is biometric data about someone who may not know. There is no setting to turn it off. Deleting the meeting or the person removes the samples from the database.

**Fix:** a setting to turn voice learning off, and a way to remove one person's samples without deleting the person.

---

## Low

| ID | Finding | Fix |
|---|---|---|
| M-1 | API keys are plain strings in the configuration, so a future log line could expose them. No current log line does. | `SecretStr` (P-4) |
| M-4 | Provider, engine and mode settings accept any text, and errors appear only later. | `Literal` types |
| M-5 | The Obsidian folder can be any folder. Notes only go into a `Meeting Minutes` subfolder with cleaned-up file names, so existing files are unlikely to be overwritten. | Check the folder when it is saved |
| L-2 | Decrypting with a wrong key returns the encrypted data instead of an error. Restoring a backup is safe, because the result is checked first. | Raise a clear error |
| L-3 | No HTTPS. Only matters when the server is reachable from a network. | Reverse proxy with TLS |
| S-3 | AI models are downloaded without a fixed version or checksum. | Pin model revisions |
| S-4 | Text in a transcript or attachment can steer the model (prompt injection). Extracted action items wait for review, but an MCP assistant that reads a transcript may have tools of its own. | Use read-only mode for MCP; keep the review step |
| N-7 | Recordings, transcripts, minutes and `config.yaml` get the system's default permissions, often readable by other accounts if the home folder is. | Make the data folder `0700` |
| N-8 | MCP calls are not logged, and read-only mode is off by default. | Log tool names and times |
| N-9 | API keys are stored as plain text in `.env` (owner-only), and the app's own key in the browser's `localStorage`. | System keychain (P-1) |
| N-10 | One query in `stats_analytics.py` still puts meeting IDs into SQL as text. The IDs are generated by the app. | Bound parameters |

---

## Closed

| ID | Finding | How it was closed |
|---|---|---|
| C-2 | Path traversal in audio files | Path must be inside the data folder |
| H-1 | WebSockets without authentication | One-time tokens |
| H-2 | CORS too permissive | Methods, headers and origins are listed explicitly |
| H-4 | No limit on AI calls | 10 calls a minute on chat, regeneration and invites; an optional limit on the whole API. Briefs and attachment summaries only have the optional limit. |
| L-1 | Restore path not checked | Restore is command-line only, checks the backup, writes to the configured database and keeps the old one |
| M-2 | Subprocess arguments | No call uses a shell; arguments are passed as lists |
| S-2 | PyYAML version | Withdrawn: the cited CVE-2024-24758 is about Undici. No known issue in PyYAML 6.0 or 6.0.3. |

Also fixed since April, without an ID here:

- Requests from other websites could reach the local server ([PR 79](https://github.com/PietKonijn007/MeetingMinutesTaker/pull/79))
- An `Upgrade` header skipped the API key check ([PR 80](https://github.com/PietKonijn007/MeetingMinutesTaker/pull/80))
- With the host check turned off, a crafted `Host` header skipped the API key check ([PR 98](https://github.com/PietKonijn007/MeetingMinutesTaker/pull/98))
- Read-only mode for AI assistants ([PR 112](https://github.com/PietKonijn007/MeetingMinutesTaker/pull/112))
- Text put into SQL in search, readable database and backup files, and recording state in `/tmp` (May 2026)

---

## Data flow

| Feature | What leaves the computer | To | When |
|---|---|---|---|
| Transcription, embeddings | Nothing (models are downloaded once) | — | — |
| Speaker detection | The full recording | pyannoteAI | Only with engine `pyannote-ai` |
| Minutes | Full transcript with speaker names, title, notes, attachment summaries | Configured provider, or the fallback | Every meeting |
| Meeting type | First 4,000 characters, title, number of speakers | Anthropic | Type not chosen and uncertain, and a key is set (N-2) |
| Chat | Question, matching excerpts, earlier messages | Configured provider | On use |
| Briefs | Information from earlier meetings with those people | Configured provider | When AI summaries or talking points are on |
| Attachments and links | Extracted text | Configured provider | On upload |
| Pasted invites | Screenshot or text | Anthropic | On use, except plain attendee lists |
| AI assistants (MCP) | Whatever the assistant asks for, including whole transcripts | The assistant's provider | When connected |
| Off-site copy | Database snapshots, recordings, documents | The folder's cloud service | When a folder is set |

With Ollama or another local server as the configured provider, those rows stay on the computer, except as described in N-2.

### Privacy law

Transcripts, email addresses and voice samples are personal data, and voice samples used to recognise people are biometric data (GDPR Article 9; similar laws exist in some US states). The app does not ask participants for consent, cannot export everything about one person, and has no control over where providers process data. Whoever records is responsible for this. This is not legal advice.

---

## Recommended order

1. **N-5** — update brotli and the other packages, turn on Dependabot alerts
2. **C-3** — keep keys out of the API and `config.yaml`
3. **N-1** — no silent failure when encryption has no key; correct the user guide
4. **N-2** — a `local_only` setting, which also reduces D-1
5. **C-1** — refuse a non-local address without an API key
6. **N-4** — remove all files with a meeting
7. **N-3**, **M-3** — check addresses before connecting
8. **S-1** — commit the lockfile
9. **H-3**, **N-6** — explain what is not encrypted, then decide on SQLCipher
10. The rest

### Before exposing the server

- Set `MM_API_KEY` and `api.rate_limit_rpm`
- Keep the server on `127.0.0.1` behind a reverse proxy with TLS, such as Caddy
- Add the public name to `api.allowed_hosts` and `api.cors_origins`; do not use `["*"]`
- Check that port 8080 is closed in the firewall
- Turn on full-disk encryption

---

## Proposals

Ideas for later, referred to by the specs. None is scheduled or fully built.

| ID | Proposal | For | Status |
|---|---|---|---|
| P-1 | API key created on first run and kept in the system keychain | C-1, N-9 | Partly: an API key exists, but is optional and stored in `.env` |
| P-2 | Encryption on by default, with `mm rotate-key` and the key in the keychain | H-3, C-3 | Not built |
| P-3 | List of allowed hosts for model servers | M-3 | Not built |
| P-4 | `SecretStr` for every key, with a test that no log line contains one | M-1 | Not built |
| P-5 | Export with names, email addresses and phone numbers replaced | D-1 | Not built |
| P-6 | Log of deletions and other destructive actions (`mm audit`) | N-4 | Not built |

---

*Review again after changes to the API, storage or data flow, and check dependencies at least every quarter.*
