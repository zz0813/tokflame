## Summary

- **What changed:**
- **Related issue:** Closes #

## Checklist

- [ ] Zero mandatory runtime dependencies added to `[project].dependencies` (keep `uvx tokflame` zero-dep & offline).
- [ ] Added deterministic unit tests under `tests/`.
- [ ] `python -m unittest discover -s tests -v` passes locally.
- [ ] `ruff check src tests` and `mypy src/tokflame` pass cleanly.
- [ ] `tokflame check .` passes with score >= 90.
