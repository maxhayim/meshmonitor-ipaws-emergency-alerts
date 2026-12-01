# Contributing to IPAWS Emergency Alerts

Thank you for your interest in contributing to IPAWS Emergency Alerts! We welcome contributions from the community and want to make the process clear and straightforward.

## Ways to Contribute

- Report bugs or request features using [GitHub Issues](https://github.com/maxhayim/meshmonitor-ipaws-emergency-alerts/issues).
- Improve documentation (README, docs/, code comments, examples).
- Submit Pull Requests (PRs) with bug fixes, improvements, or new features.

## Code Style

- Follow **PEP 8** (Python style guide) for clean, consistent code.
- Add comments where needed for clarity.
- Use docstrings for functions, classes, and modules.
- Keep things simple (KISS principle). The script uses the **Python standard library only**; a new runtime dependency needs a strong reason and a compatible license.
- Keep Python 3.8 compatibility.
- Keep mesh messages short (200 characters max) and emoji-led. Never cut the event, area, expiry, or "via IPAWS" attribution.
- Never invent alerts. Report only what IPAWS publishes. Demo and test content must say SIMULATED or SYNTHETIC.
- Never add EAS attention tones, SAME headers, or anything that imitates official alert origination.
- Filtering must use the official geocodes in the alert, never keyword matching on area text.
- Relaying must stay disabled by default.

## Adding an event code

Append one line to `EVENT_REGISTRY` in `ipaws_emergency_alerts.py` (code, name, category, emoji, default on/off), and add a test. Prefer `default_on=False` for watches, statements and advisories.

## Pull Request Guidelines

1. **Fork** the repository.
2. Create a new branch for your feature or bugfix:
   ```bash
   git checkout -b feature/my-new-feature
   ```
3. Commit changes with clear, descriptive messages.
4. Run the tests (below) and make sure they pass.
5. Update `CHANGELOG.md` and the docs when behavior or configuration changes.
6. Open a Pull Request and describe your changes.

## Tests

```bash
pip install -r requirements-dev.txt
python3 -m pytest -q
```

The suite is fully offline. Use the synthetic builders in `tests/conftest.py` or the fixtures in `tests/fixtures/`, never live API calls, and never commit real alert content (alerts can contain personal details, for example in missing-person alerts). New features need tests.

## Icon

`docs/assets/logo.svg` is the editable master. After changing it, regenerate the PNG and favicon files:

```bash
pip install pillow
python3 tools/build_icons.py
```

## Geography tables

The embedded state and county FIPS tables are generated from U.S. Census Bureau files:

```bash
python3 tools/build_geography.py national_state2020.txt national_county2020.txt 2024_Gaz_counties_national.txt
```

## Community

We value respectful collaboration. By contributing, you agree to follow our [Code of Conduct](CODE_OF_CONDUCT.md).

Thank you for helping make this project welcoming!
