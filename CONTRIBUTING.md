# Contributing

For a bug, include the command, Python version, operating system and a minimal example using public or synthetic data. For scoring changes, show the observed evidence, the old score and the proposed score.

Run `python3 -m unittest discover -s tests -v` from the checkout. Test installed CLI changes from a temporary directory after `python -m pip install .` in a fresh virtual environment. Tests use temporary SQLite databases and mocked responses.

Open a focused pull request with the behavior change and the verification performed. Preserve UTC observation dates, stable repository IDs and missing-baseline semantics. Describe changes to report text in both language guides when they affect users. Contributions are licensed under the project's MIT license.
