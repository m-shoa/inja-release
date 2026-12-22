#!/bin/bash
LAST_TAG=$(git describe --tags --abbrev=0 2>/dev/null || echo "")
if [ -z "$LAST_TAG" ]; then
  git log --oneline -n 20
else
  echo "📋 Commits since $LAST_TAG:"
  git log "$LAST_TAG"..HEAD --oneline --no-merges
fi