# Ornith-Agent workspace

- Read README.md and CONTRIBUTING.md before changing setup or profiles.
- Preserve existing user profiles and model aliases. Use temporary directories for tests.
- Run `python3 scripts/check_policy.py` and the offline Windows smoke checks first. Live inference is optional and must be bounded.
- Keep private logs, credentials, model weights and user sessions out of the repository.
- Enforce loopback-only endpoints, lean defaults, and bounded failures; do not add silent cloud fallbacks.
- Link changes to an issue and report which checks actually ran.
