# Security

- Never commit credentials. `.env` is git-ignored; use `.env.example` as a template.
- If you find a leaked key or token in the repository history, do not open a public issue — contact the maintainer privately via LinkedIn (https://www.linkedin.com/in/ekazmiruk) so the key can be revoked and history cleaned.
- Collectors call third-party APIs with the user's own credentials and must respect their rate limits and terms (see `docs/sources.md`).
