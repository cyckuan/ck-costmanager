#!/usr/bin/env bash
# Run every test file in tests/; exit non-zero if any fails. Needs node and python3 only.
cd "$(dirname "$0")/.." || exit 1
rc=0
for t in tests/test_*.py; do python3 "$t" || rc=1; done
exit $rc
