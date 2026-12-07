# Security policy

This desk places real orders on an Interactive Brokers account. Please report security problems privately, not in a public issue.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**.

Please include:

- what an attacker can do, and what they need first (for example network access, a tailnet device or a local account);
- the files and lines involved, or the steps to reproduce it against the **demo** mode or a paper account;
- whether it can affect a live account.

Do not test against a live account or anyone else's deployment.

## Scope

In scope: the desk service (`backend/`), the page (`frontend/`), and the deployment files in `deploy/` and `tools/`.

Out of scope: IB Gateway, IBC, Tailscale and other third-party software. Report those to their maintainers.
