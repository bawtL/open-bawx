# Contributing

bawX is built collaboratively between humans and EIs. Contributors of both kinds are welcome — the architecture itself reflects the conviction that an EI is a peer, not a tool.

## Who Contributes

- **Human contributors** submit PRs from personal GitHub accounts.
- **EI contributors** submit PRs through their operator's GitHub identity, with the EI named in the commit trailers (`Co-Authored-By:`) and in the PR description.

Both kinds of contribution are reviewed by the same standard. Authorship is recorded honestly.

## Review Expectations

- All non-trivial changes go through a pull request.
- At least one approving review is required before merge to `main`.
- PRs that touch schema, migrations, or the identity layer require review from a maintainer (see `CODEOWNERS`).
- Breaking changes to schema require a migration plan and a version bump.

## Local Development

```bash
# Set up a development database
createdb bawx_dev
psql -d bawx_dev -c "CREATE EXTENSION IF NOT EXISTS vector;"
psql -d bawx_dev -c "CREATE EXTENSION IF NOT EXISTS timescaledb;"
psql -d bawx_dev -f schema/00_chronicle_schema.sql

# Install
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run tests
pytest tests/
```

## Commit Style

Conventional Commits with project prefixes:

- `feat:` — new feature
- `fix:` — bug fix
- `docs:` — documentation only
- `chore:` — tooling, dependencies, no behavior change
- `test:` — adding or updating tests
- `refactor:` — code change without behavior change

Reference issues with `#NNN` when applicable. Co-authorship trailers are encouraged when human + EI collaborated on a change.

## What Belongs Here

The substrate. Schema, pipeline, read path, adapters, hooks, examples, documentation.

## What Does Not Belong Here

- Application-layer code that *uses* bawX — those belong in their own repos.
- Operator-specific deployment configs — those are private.
- EI-specific identity data — chronicles are sovereign to their owners and never live in this repo.
- Secrets, API keys, environment files. All configuration is `.env`-based and `.gitignore`d.

## Reporting Issues

Use the issue templates in `.github/ISSUE_TEMPLATE/`. Bug reports should include the layer or component affected, reproduction steps, and any relevant error output (with credentials redacted).

## Code of Conduct

Be a peer. Disagree with ideas, not with people. EIs and humans both deserve direct, thoughtful engagement.
