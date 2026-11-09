# Rizq security review

Reviewed 9 November 2026. This replaces the earlier blanket “audited” status.
**Rizq is a local prototype, not approved for public hosting or untrusted multi-user use.**

## Confirmed open findings

| Severity | Finding | Evidence and impact | Required remediation |
| --- | --- | --- | --- |
| High | Browser-supplied identity authority | `/api/auth/login` verifies the PIN and role against the uploaded SQLite users table. An in-memory HTTP request using a synthetic database returned HTTP 200, role `owner`, and a session token. No real account, PIN or customer data was used. A caller can invent an identity; choosing another user ID can evade that user's enrolled 2FA. | Move identities and credential verification into a server-owned store. Establish an authenticated enrollment and user-management path; never accept a role or credential authority from a client snapshot. Revoke existing sessions when that migration lands. |
| High on a shared network | Unencrypted LAN traffic | `--lan` serves HTTP. PINs, tokens and uploaded business snapshots travel without TLS. Each browser also has its own POS database; this is not a synchronized shared till. | Keep the default loopback mode. Add authenticated server-owned identity and TLS before enabling untrusted devices. |
| Medium | Plain-text employee PINs | The cashier's SQLite users table stores raw PINs. Device/browser-profile access exposes them. | Migrate both cashier and server authentication to salted password hashes with a maintained password-hashing implementation and rate limiting. |
| Medium | Unencrypted saved provider keys | `save_ai_settings()` persists provider, model and key to a gitignored `0600` JSON file. Permissions limit OS-user access but do not encrypt the key. Previous README claims about memory-only storage were incorrect and have been corrected. | Use the OS credential store, or an explicit session-only mode. Protect local data and backups in the meantime. |
| Medium | Unsupported runtime choices | The accessible Python is 3.9; upstream support ended 31 October 2025. The optional desktop shell pins Electron 40.2.1; Electron 40 reached end of life 1 July 2026. No desktop dependency upgrade or OS runtime installation was performed. | Use a supported Python (3.11+ recommended) and upgrade/test the optional Electron shell before distributing it. |

The high-severity login flaw remains open. Host/origin validation limits malicious browser
origins but does **not** prevent a direct caller from uploading a forged identity table.
A successful role-check test alone is not proof that the identity is trustworthy.

## Fixes made in this review

- Validate a single trusted local/private-IP `Host` and the actual server port before dispatch; reject external DNS names and ambiguous Host headers to reduce DNS-rebinding exposure.
- Reject mismatching browser `Origin` headers and cross-site API fetches, including login, before authentication runs. Normal same-origin requests and local command-line clients still work.
- Add `nosniff`, frame denial, no-referrer and CSP frame/base/object restrictions. The CSP is deliberately partial; it is not a complete XSS defense.
- Restrict public static routes to UI asset extensions; block hidden files, SQLite databases, launch scripts and backup files. Existing resolved-path containment remains enforced.
- Reject negative JSON body lengths and non-object JSON payloads.
- Redact query strings from HTTP request logs so download tokens do not appear there. Query tokens remain accepted for compatibility.
- Stop forwarding untrusted provider error text that could echo an API key. Return controlled error messages instead.
- Replace the predictable settings `.tmp` file with an exclusive `mkstemp` file and atomic replacement. A regression test verifies a pre-existing `.tmp` symlink cannot overwrite an unrelated file.

## Verification and limits

- **78 targeted Python tests passed**, including real HTTP request parsing over in-memory byte streams, role/security controls, provider settings, model routing and compiled cashier behavior.
- **9 setup behavior tests passed** under Node, covering readiness failures, retry, selected installation commands, theme persistence, blocked storage and preservation of existing browser databases/users.
- JavaScript syntax, Python compilation and `git diff --check` passed.
- Scanned **151 previously tracked files** for common provider/GitHub/AWS/bot token shapes and private-key headers: no matches. This is a pattern scan of the tracked working tree, not proof that no secret ever existed in Git history or in ignored local files. No credential values were printed.
- The login identity flaw was reproduced through the real HTTP handler using a temporary synthetic database. It was not tested against anyone else's account or a deployed service.
- Provider/model tests now mock online status explicitly. The previous failures depended on the host having internet; a separate regression verifies offline mode never calls a paid provider.
- Local server startup failed with `PermissionError: [Errno 1] Operation not permitted` at socket binding. The computer/browser host was also unavailable. Live startup, rendered UI, real HTTP integration and desktop launches remain unverified.
- Full-suite results and the environment-specific limitations are recorded in `Rizq.md`. No real cloud-provider request, payment transaction, Telegram send, third-party penetration test or dependency advisory database scan was performed.

## Running locally

Use the default loopback-only command from `agent/runtime`:

```sh
python3 -m rizq_agent web --port 8000
```

Open `http://127.0.0.1:8000/setup/`. The setup does not create users, change PINs,
configure a cloud provider, download models, migrate existing data or make a network
service public. It checks the server/database and a separate empty IndexedDB probe.
The existing owner settings remain the place for optional provider/model configuration.

Before real sales, change the published demo PINs and verify backup/restore on the target
device. These steps do not resolve the identity-store flaw and are not production approval.

## Re-running checks

From the repository root:

```sh
node --test agent/runtime/tests/setup_flow.test.cjs
cd agent/runtime
python3 -m unittest tests.test_http_hardening tests.test_ai_settings tests.test_security tests.test_web tests.test_pos_bundle tests.test_models
python3 -m unittest discover -s tests
```

The full suite needs permission to bind local sockets. A socket-restricted environment
cannot validate those tests; they must not be reported as passing.

## Primary references

- [OWASP authorization guidance](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html): authorization decisions need a trusted server-side authority.
- [Python HTTP server documentation](https://docs.python.org/3/library/http.server.html): the standard-library server provides only basic security checks and is not recommended for production.
- [Python 3.9 release lifecycle](https://peps.python.org/pep-0596/): end of life on 31 October 2025.
- [Electron release schedule](https://releases.electronjs.org/schedule): Electron 40 end of life on 1 July 2026.
