# Security policy

The current beta accepts security fixes on `main`. Report a suspected vulnerability privately using GitHub's **Report a vulnerability** button in the repository's Security tab where available. If the button is unavailable, open an issue asking the maintainer to establish a private channel. Include technical details only after that channel is available.

Use a read-only credential limited to public repositories. Export it as `GITHUB_TOKEN` or `GH_TOKEN`. On macOS, the scheduled command also accepts `--keychain` for a generic password with service `GitHub-Radar` and account `github-token`.

Radar stores upstream API responses locally, including repository text and commit metadata. Treat databases, backups, generated reports, and scheduler logs as private until you review them. If a token was exposed, revoke it at the issuer before sharing diagnostics.
