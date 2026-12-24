#!/usr/bin/env bash
# Trusted PostgreSQL custom archives only. Uses the container's local socket.
set -euo pipefail
umask 077
fail() { echo "$*" >&2; exit 1; }
[[ $# == 5 ]] || fail "Usage: bash scripts/portable_snapshot.sh backup|restore CONTAINER USER DATABASE PATH.dump"
action=$1
container=$2
role=$3
database=$4
archive=$5
[[ "$container" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || fail "Invalid container"
[[ "$database" =~ ^[a-zA-Z_][a-zA-Z_0-9]{0,62}$ ]] || fail "Invalid database"
[[ "$role" =~ ^[a-zA-Z_][a-zA-Z_0-9]{0,62}$ ]] || fail "Invalid role"
[[ "$archive" == *.dump && "$archive" != -* ]] || fail "Expected a .dump path"
case "$database" in postgres|template0|template1) fail "Use an application database";; esac

check_database() {
  local result
  result=$(docker exec "$container" psql -XAtq -v ON_ERROR_STOP=1 -U "$role" -d "$database" -c "
    SELECT revision FROM mkb_portable_release WHERE revision=1
      AND NOT EXISTS (SELECT FROM custom_skills)
      AND NOT EXISTS (SELECT FROM background_jobs WHERE upper(status::text)
        IN ('RUNNING','PENDING','QUEUED','CANCELLING'))
      AND NOT EXISTS (SELECT FROM post_processor_scripts p LEFT JOIN mkb_script_sources s USING(script_id)
        WHERE p.storage_path IS DISTINCT FROM 'sql:sha256:' || encode(sha256(s.body),'hex'))")
  [[ "$result" == 1 ]] || fail "Check migration marker, skills, scripts and active jobs."
}

checksum() {
  python3 - "$archive" "$1" <<'PY'
import hashlib
import sys
from pathlib import Path
path = Path(sys.argv[1])
sidecar = Path(str(path) + ".sha256")
digest = hashlib.sha256()
with path.open("rb") as stream:
    for chunk in iter(lambda: stream.read(4 << 20), b""):
        digest.update(chunk)
if sys.argv[2] == "write":
    with sidecar.open("x") as out:
        out.write(f"{digest.hexdigest()}  {path.name}\n")
elif sidecar.exists() and sidecar.read_text().split()[0] != digest.hexdigest():
    raise SystemExit("Checksum mismatch")
print("SHA-256", digest.hexdigest())
PY
}

case "$action" in
  backup)
    check_database
    [[ ! -e "$archive" && ! -e "$archive.sha256" ]] || fail "Output exists"
    partial=$(mktemp "$archive.partial.XXXXXXXX")
    trap 'unlink "$partial"' EXIT
    docker exec "$container" pg_dump -U "$role" -d "$database" -Fc -Z1 --no-owner --no-acl > "$partial"
    docker exec -i "$container" pg_restore -l < "$partial" >/dev/null
    # Same-filesystem, atomic publication without replacing any existing file.
    ln "$partial" "$archive"
    checksum write
    ;;
  restore)
    [[ -s "$archive" ]] || fail "Missing archive"
    checksum read
    docker exec -i "$container" pg_restore -l < "$archive" | grep -E ' TABLE DATA public mkb_portable_release ' >/dev/null
    # This must fail for an existing database, even an empty one.
    docker exec "$container" createdb -U "$role" -T template0 "$database"
    docker exec -i "$container" pg_restore -U "$role" --no-owner --no-acl --exit-on-error \
      --single-transaction -d "$database" < "$archive"
    check_database
    ;;
  *) fail "Unknown command";;
esac
echo "Completed $action for $database"
