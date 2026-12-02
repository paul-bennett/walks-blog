#!/usr/bin/env bash
# Pull pre-built live and staging sites from the private paul-bennett/blog-built repo.
# Intended to be run on your web host via cron (e.g. every 10 minutes).
#
# Required: git, rsync, ssh (with a READ-ONLY deploy key registered on paul-bennett/blog-built).
#
# Configuration (set in environment or edit defaults below):
#   REPO_URL      - SSH URL of your private built-output repo
#   SSH_KEY       - Path to the read-only SSH private key on your host
#   LIVE_DIR      - Document root for the live site
#   STAGING_DIR   - Document root for the staging site (leave empty to skip)
#   STATE_DIR     - Directory to store last-deployed commit hashes & lockfile

set -euo pipefail

REPO_URL="${REPO_URL:-git@github.com:paul-bennett/blog-built.git}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/id_blog_built_ro}"
LIVE_DIR="${LIVE_DIR:-$HOME/public_html}"
STAGING_DIR="${STAGING_DIR:-$HOME/staging_html}"
STATE_DIR="${STATE_DIR:-$HOME/.blog-pull}"

mkdir -p "$STATE_DIR"

# Prevent overlapping cron runs
LOCK_FILE="$STATE_DIR/pull.lock"
exec 9>"$LOCK_FILE"
if command -v flock >/dev/null 2>&1; then
  flock -n 9 || exit 0
fi

export GIT_SSH_COMMAND="ssh -i $SSH_KEY -o IdentitiesOnly=yes -o BatchMode=yes"

sync_branch() {
  local branch="$1"
  local target_dir="$2"
  local state_file="$STATE_DIR/sha_${branch}"

  [ -n "$target_dir" ] || return 0

  # Cheap remote check: exit immediately if nothing changed
  local remote_sha
  remote_sha=$(git ls-remote "$REPO_URL" "refs/heads/${branch}" | awk '{print $1}')
  [ -n "$remote_sha" ] || return 0

  local local_sha=""
  [ -f "$state_file" ] && local_sha=$(cat "$state_file")
  if [ "$remote_sha" = "$local_sha" ]; then
    return 0
  fi

  local tmp
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN

  git clone --quiet --depth 1 --branch "$branch" --single-branch "$REPO_URL" "$tmp/site"
  rm -rf "$tmp/site/.git"

  mkdir -p "$target_dir"
  # Defence-in-depth: never sync executable scripts onto a static-only docroot,
  # and preserve host-managed .well-known/ (ACME) and staging auth files.
  local common_excludes=(
    --exclude='.well-known/'
    --exclude='*.php'
    --exclude='*.phtml'
    --exclude='*.cgi'
    --exclude='*.pl'
    --exclude='*.py'
    --exclude='*.sh'
  )
  if [ "$branch" = "staging" ]; then
    rsync -az --delete \
      "${common_excludes[@]}" \
      --exclude='.htpasswd' \
      --exclude='.htaccess' \
      "$tmp/site/" "$target_dir/"
  else
    rsync -az --delete \
      "${common_excludes[@]}" \
      "$tmp/site/" "$target_dir/"
  fi

  printf '%s\n' "$remote_sha" > "$state_file"
  rm -rf "$tmp"
  trap - RETURN
}

sync_branch live "$LIVE_DIR"
sync_branch staging "$STAGING_DIR"
