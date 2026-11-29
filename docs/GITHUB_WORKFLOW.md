# GitHub Development Workflow

## Source of truth

The private GitHub repository is the canonical source for Latino Market Club. Release ZIP files are installation artifacts, not the development history.

## Branches

- `main` is the last reviewed, test-passing baseline.
- Development work happens on short-lived branches named `agent/<description>`.
- Changes should reach `main` through a pull request after automated tests pass.

## Releases

- Runtime versions use semantic-style tags such as `v1.8.12`.
- A release package should be built from a reviewed commit on `main`.
- Release ZIPs must exclude credentials, tokens, databases, logs, snapshots, runtime state, and local profiles.
- **A release is not complete until GitHub is synchronized with the exact delivered source.** The release commit must include the runtime version, changelog, configuration defaults, strategy/risk code, migration logic, and regression tests that correspond to the delivered ZIP.
- After synchronization, verify the committed version and changelog on `main`; do not allow a local ZIP to become newer than GitHub.
- When a release is produced outside GitHub first, immediately back-sync it through a short-lived release branch and PR before starting the next version.

## Secrets and local state

Never commit:

- `.env` or Streamlit secrets
- Schwab app secrets, OAuth tokens, authorization codes, or account hashes
- databases and SQLite sidecar files
- runtime state, logs, snapshots, or local profiles
- private keys or certificates

The repository hygiene guard and `.gitignore` are defense in depth; they do not replace careful review.

## Validation expectations

Every behavioral change should include the most relevant combination of:

1. unit/regression tests;
2. adversarial tests for safety and failure modes;
3. replay or recorded-market-data comparison where applicable;
4. explicit confirmation that unrelated strategy/risk configuration did not change.

Trading and risk changes should be small and reversible. Avoid bundling unrelated strategy changes into one pull request.

## Release completion checklist

A version is considered delivered only when all applicable items are complete:

1. the final ZIP was built and locally validated;
2. the same source was synchronized to a release branch;
3. the changelog and version identifiers match the ZIP;
4. automated CI/regression tests pass on the PR;
5. the PR is merged into `main`;
6. `main` is re-read to confirm the expected version and key release files.
