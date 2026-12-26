# Security policy

Do not file public issues containing credentials, private repository content, or personal Telegram data.
Revoke exposed tokens immediately and rotate all dependent secrets.

The orchestrator uses a repository-scoped GitHub token, Telegram user allowlisting,
encrypted GitHub Actions Secrets, organization-bound dispatch validation, HTTPS-only
provider endpoints, isolated branches, and human-reviewed pull requests. These controls
reduce risk but do not make AI-generated changes inherently safe. Review every proposed
diff and test it before merging.
