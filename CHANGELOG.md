# Changelog

## 0.1.0 (unreleased)

First version.

- `warngate run`: run pytest, record deprecation warnings with the project
  line that triggers each, and fail only on warnings not in a baseline.
- `warngate check`: gate records made by `pytest --warngate-dir`.
- `warngate forecast`: run on today's Python and the next one, and link each
  error there to the warning that announced it.
- Output as text, JSON, or GitHub annotations plus a job summary.
- GitHub Action with `run` and `forecast` commands.
- `[tool.warngate]` settings in pyproject.toml.
