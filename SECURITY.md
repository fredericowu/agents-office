# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's private vulnerability
reporting instead: the **Security** tab of this repository, then **Report a vulnerability**. Include
the affected version, the steps to reproduce, and the impact you observed.

You can expect an acknowledgement within a few days. Fixes ship as a new release; the advisory is
published once a fixed version is available.

## Supported versions

Only the latest released version receives security fixes.

## How the repository protects itself

- Every workflow that runs for a pull request uses the `pull_request` event, runs on GitHub-hosted
  runners, and gets a read-only `GITHUB_TOKEN`. Pull requests from forks receive no secrets.
- Workflows from first-time outside contributors wait for a maintainer's approval before they run.
- Third-party actions are pinned to a full commit SHA and kept current by Dependabot.
- Every pull request is scanned for secrets (gitleaks and trufflehog, see `CONTRIBUTING.md`).
- Releases publish through PyPI Trusted Publishing (OIDC) from a protected environment: no publishing
  token is stored in the repository.

## Support

For anything that is not a security problem, write to info@tekflox.com or open an issue at https://github.com/fredericowu/agents-office/issues.
