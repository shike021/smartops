#!/usr/bin/env sh
set -eu

pytest
(cd guard && cargo test)

