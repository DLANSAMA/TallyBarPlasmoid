#!/usr/bin/env bash
set -euo pipefail

cat > src/feature.py <<'EOF'
def greet() -> str:
    return "hello tallybar"
EOF

cat > src/other_session.py <<'EOF'
X = 2  # in-progress work by sibling session
EOF
