#!/bin/sh
set -eu

app_dir="$1"
shift
hash_file="$app_dir/node_modules/.compose-dependencies-hash"
current_hash="$(sha256sum "$app_dir/package.json" "$app_dir/package-lock.json" | sha256sum | cut -d ' ' -f 1)"

if [ ! -f "$hash_file" ] || [ "$(cat "$hash_file")" != "$current_hash" ]; then
  npm ci --prefix "$app_dir"
  printf '%s\n' "$current_hash" > "$hash_file"
fi

exec "$@"