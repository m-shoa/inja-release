#!/bin/bash

# توقف فوری اسکریپت در صورت بروز هرگونه خطا
set -e

VERSION=$1
MESSAGE=$2
PYTHON_BIN="${PYTHON_BIN:-python3}"
GIT_REMOTE="${GIT_REMOTE:-origin}"
DEVELOPMENT_BRANCH="${DEVELOPMENT_BRANCH:-dev}"
PRODUCTION_BRANCH="${PRODUCTION_BRANCH:-main}"
VERSION_VARIABLE="${VERSION_VARIABLE:-APP_VERSION}"
VERSION_FILE="${VERSION_FILE:-}"
CHANGELOG_JSON="${CHANGELOG_JSON:-changelog.json}"
CHANGELOG_FILE="${CHANGELOG_FILE:-CHANGELOG.md}"
MIGRATIONS_PATH="${MIGRATIONS_PATH:-migrations}"
TAG_PREFIX="${TAG_PREFIX:-v}"
TAG_NAME="${TAG_PREFIX}${VERSION}"

# بررسی وارد کردن شماره ورژن به عنوان پارامتر اول
if [ -z "$VERSION" ]; then
  echo "❌ Error: Please provide a version number."
  echo "Usage: ./deploy.sh 2.2.2 \"Commit description\""
  exit 1
fi

if [ -z "$VERSION_FILE" ] && [ -f "manage.py" ]; then
  SETTINGS_MODULE=$(grep -m 1 'DJANGO_SETTINGS_MODULE' manage.py | sed -E "s/.*,[[:space:]]*['\"]([^'\"]+)['\"].*/\1/")
  if [ -n "$SETTINGS_MODULE" ]; then
    SETTINGS_PATH=$(printf '%s' "$SETTINGS_MODULE" | tr '.' '/')
    if [ -f "${SETTINGS_PATH}.py" ]; then
      VERSION_FILE="${SETTINGS_PATH}.py"
    elif [ -f "${SETTINGS_PATH}/__init__.py" ]; then
      VERSION_FILE="${SETTINGS_PATH}/__init__.py"
    fi
  fi
fi

if [ -z "$VERSION_FILE" ] || [ ! -f "$VERSION_FILE" ]; then
  echo "❌ Error: Version file not found."
  echo "Set VERSION_FILE to the project file containing the version variable."
  exit 1
fi

# تنظیم پیام کامیت: اگر پیام ورودی وارد نشده بود، از پیام ثابت همراه با شماره ورژن استفاده می‌شود
if [ -z "$MESSAGE" ]; then
  COMMIT_MSG="Bump version to $TAG_NAME"
else
  COMMIT_MSG="$MESSAGE"
fi

# اطمینان از تمیز بودن شاخه فعلی و نبودن تغییرات ثبت‌نشده قبل از شروع عملیات
if [[ -n $(git status --porcelain) ]]; then
  echo "⚠️ Warning: You have uncommitted changes!"
  echo "Please commit your changes on the $DEVELOPMENT_BRANCH branch first, then run the script again."
  exit 1
fi

echo "🚀 Starting release process for $TAG_NAME ..."

# ۱. انتقال به شاخه dev و دریافت آخرین تغییرات از مخزن
git checkout "$DEVELOPMENT_BRANCH"
git pull "$GIT_REMOTE" "$DEVELOPMENT_BRANCH"

# ۲. به‌روزرسانی خودکار مقدار نسخه در فایل پیکربندی پروژه
echo "📝 Updating version to $VERSION in $VERSION_FILE ..."
"$PYTHON_BIN" - "$VERSION_FILE" "$VERSION_VARIABLE" "$VERSION" <<'PY'
import json
import re
import sys
from pathlib import Path

file_path, variable, version = sys.argv[1:]
path = Path(file_path)
content = path.read_text(encoding="utf-8")
pattern = re.compile(
    r"^([ \t]*" + re.escape(variable) + r"[ \t]*=[ \t]*)(['\"])(.*?)\2",
    re.MULTILINE,
)
updated, count = pattern.subn(
    lambda match: match.group(1) + json.dumps(version),
    content,
    count=1,
)
if count == 0:
    raise ValueError(f"{variable} was not found in {file_path}")
path.write_text(updated, encoding="utf-8")
PY

# ۳. تولید خودکار فایل CHANGELOG.md از روی changelog.json برای نمایش در گیت‌هاب
echo "📄 Generating $CHANGELOG_FILE from $CHANGELOG_JSON ..."
"$PYTHON_BIN" - "$CHANGELOG_JSON" "$CHANGELOG_FILE" <<'PY'
import json
import sys
from pathlib import Path

source_path, output_path = map(Path, sys.argv[1:])
if not source_path.is_file():
    raise FileNotFoundError(f"{source_path} was not found in the project root")
releases = json.loads(source_path.read_text(encoding="utf-8"))

type_labels = {
    "new": "✨ ویژگی‌های جدید (Added)",
    "improved": "⚡ بهبودها (Changed)",
    "fixed": "🐛 رفع خطاها (Fixed)",
}
lines = ["# تاریخچه تغییرات (Changelog)\n"]
for release in releases:
    lines.append(
        f"## نسخه {release['version']} ({release.get('date', '')}) "
        f"- {release.get('title', '')}\n"
    )
    grouped = {"new": [], "improved": [], "fixed": []}
    for item in release.get("changes", []):
        change_type = item.get("type", "improved")
        grouped.setdefault(change_type, []).append(item["text"])
    for change_type, label in type_labels.items():
        if grouped.get(change_type):
            lines.append(f"### {label}")
            for text in grouped[change_type]:
                lines.append(f"- {text}")
            lines.append("")
    lines.append("---\n")
output_path.write_text("\n".join(lines), encoding="utf-8")
PY

# ۴. کامیت کردن تغییر نسخه و فایل‌های چنج‌لاگ در شاخه dev و ارسال به گیت‌هاب
git add -- "$VERSION_FILE" "$CHANGELOG_JSON" "$CHANGELOG_FILE"
git diff --cached --quiet || git commit -m "$COMMIT_MSG"
git push "$GIT_REMOTE" "$DEVELOPMENT_BRANCH"

# ۵. انتقال به شاخه انتشار، ذخیره وضعیت قبلی و ادغام شاخه توسعه
echo "📤 Merging into main and triggering auto-deployment..."
git checkout "$PRODUCTION_BRANCH"
git pull "$GIT_REMOTE" "$PRODUCTION_BRANCH"
OLD_MAIN_HEAD=$(git rev-parse HEAD)
git merge "$DEVELOPMENT_BRANCH" --no-edit
NEW_MAIN_HEAD=$(git rev-parse HEAD)
git push "$GIT_REMOTE" "$PRODUCTION_BRANCH"

# ۶. ثبت تگ نسخه جدید در صورت نبودن و ارسال آن به گیت‌هاب
echo "🏷️ Creating and pushing tag $TAG_NAME ..."
if ! git rev-parse "$TAG_NAME" >/dev/null 2>&1; then
  git tag -a "$TAG_NAME" -m "Release version $VERSION"
fi
git push "$GIT_REMOTE" "$TAG_NAME"

# ۷. بازگشت خودکار به شاخه dev برای ادامه توسعه
git checkout "$DEVELOPMENT_BRANCH"

echo ""
echo "✅ Version $TAG_NAME has been updated, changelog generated, deployed, and tagged successfully!"

# ۸. بررسی هوشمند وجود فایل مایگریشن جدید و نمایش هینت در صورت نیاز
if git diff --name-only "$OLD_MAIN_HEAD" "$NEW_MAIN_HEAD" | grep -Fq "$MIGRATIONS_PATH/"; then
  echo ""
  echo "💡 DATABASE MIGRATION HINT:"
  echo "New migration files were detected in this release!"
  echo "Verify the deployment log and confirm the application and database are compatible."
fi