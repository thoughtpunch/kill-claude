# Security Policy

## Supported Versions

Security fixes are applied to the latest `0.x` release on `main`.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities (such as credential leaks, symlink traversal, unsafe history rewrites, or arbitrary file deletion).

Instead, report vulnerabilities privately via:
- GitHub Private Vulnerability Reporting: https://github.com/thoughtpunch/kill-claude/security/advisories/new
- Or email: `dan@thoughtpunch.com`

Include a minimal reproduction (using synthetic data only) and affected version/commit SHA. We aim to acknowledge reports within 72 hours and publish a fix with credit once verified.

## Security Design Principles

- **Dry-run by default** for `sweep`, `history`, and `pr` (`guard` supports `--dry-run` and never overwrites differing files without `--overwrite`).
- **Backups before mutation:** `sweep` writes a private (`0600`) tarball before deleting files; `history` creates a full `git clone --mirror` backup outside the repository before running `git-filter-repo`.
- **No automatic force-pushes:** `history` prints explicit OID-bound `--force-with-lease=<ref>:<oid>` commands for human review.
- **No secret printing:** `scan` redacts matched snippets and performs metadata-only OS Keychain existence checks (never reads secret values).
