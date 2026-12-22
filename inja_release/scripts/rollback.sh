#!/bin/bash

# توقف فوری اسکریپت در صورت بروز هرگونه خطا
set -e

TARGET_VERSION=$1
GIT_REMOTE="${GIT_REMOTE:-origin}"
DEVELOPMENT_BRANCH="${DEVELOPMENT_BRANCH:-dev}"
PRODUCTION_BRANCH="${PRODUCTION_BRANCH:-main}"
TAG_PREFIX="${TAG_PREFIX:-v}"

# بررسی وارد کردن شماره نسخه مقصد برای بازگشت
if [ -z "$TARGET_VERSION" ]; then
  echo "❌ Error: Please provide the target version to rollback to."
  echo "Usage: ./rollback.sh 2.2.2"
  echo "Available tags:"
  git tag --sort=-creatordate | head -n 5
  exit 1
fi

TAG_NAME="${TAG_PREFIX}${TARGET_VERSION}"

# بررسی وجود تگ در مخزن گیت
if ! git rev-parse "$TAG_NAME" >/dev/null 2>&1; then
  echo "❌ Error: Tag $TAG_NAME does not exist!"
  echo "Available tags:"
  git tag --sort=-creatordate | head -n 5
  exit 1
fi

# اطمینان از تمیز بودن محیط کاری قبل از شروع
if [[ -n $(git status --porcelain) ]]; then
  echo "⚠️ Warning: You have uncommitted changes!"
  echo "Please commit or stash your changes before running rollback."
  exit 1
fi

# دریافت تایید نهایی از کاربر برای جلوگیری از اجرای تصادفی
read -p "⚠️ Are you sure you want to rollback production to $TAG_NAME? (y/n): " CONFIRM
if [[ "$CONFIRM" != "y" && "$CONFIRM" != "Y" ]]; then
  echo "🚫 Rollback cancelled."
  exit 0
fi

echo "⏪ Starting rollback process to $TAG_NAME ..."

# ۱. انتقال به شاخهٔ انتشار و دریافت آخرین وضعیت
git checkout "$PRODUCTION_BRANCH"
git pull "$GIT_REMOTE" "$PRODUCTION_BRANCH"

# ۲. بازگردانی تمام فایل‌های پروژه در شاخه main به وضعیت دقیق تگ هدف (بدون دستکاری تاریخچه گیت)
git checkout "$TAG_NAME" -- .

# ۳. ثبت کامیت بازگشت در شاخه main
git add .
git commit -m "Rollback production to $TAG_NAME"

# ۴. ارسال بازگردانی به مخزن و آغاز استقرار از سوی وب‌هوک
echo "📤 Pushing rollback to $PRODUCTION_BRANCH and triggering server update..."
git push "$GIT_REMOTE" "$PRODUCTION_BRANCH"

# ۵. هماهنگ‌سازی شاخهٔ توسعه با شاخهٔ انتشار، بدون جایگزینی کدهای آن
echo "🔄 Switching to '$DEVELOPMENT_BRANCH' and syncing branch history automatically..."
git checkout "$DEVELOPMENT_BRANCH"
git merge "$PRODUCTION_BRANCH" -s ours --no-edit
git push "$GIT_REMOTE" "$DEVELOPMENT_BRANCH"

echo ""
echo "✅ Rollback to $TAG_NAME completed and '$DEVELOPMENT_BRANCH' branch history is automatically synced!"
echo "ℹ️ Note: Your local '$DEVELOPMENT_BRANCH' branch still has all your latest code so you can fix the bug safely."
echo ""
echo "💡 SERVER DATABASE HINT (Do NOT run locally):"
echo "If the rolled-back version included database migrations, follow your application's documented recovery procedure on the server."