# Tests

Run all tests with `bash tests/run.sh` (needs node and python3; no npm install, network or real ~/.claude needed).

- `test_cost.py` runs every `scripts/cost.js` command in a temp HOME and log dir.
- `test_assets.py` runs both `assets/generate-*.js` scripts against a fake `canvas` module in a temp dir.
