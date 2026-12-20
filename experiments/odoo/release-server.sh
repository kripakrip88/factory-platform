#!/usr/bin/env bash
set -euo pipefail
umask 077

github=https://github.com/kripakrip88/factory-platform.git
branch=refs/heads/feature/experiment-carbon
stand=/opt/experiments/odoo
repo=/opt/git/factory-platform.git
live=$stand/addons-extra
stage=$stand/dryrun/addons-extra
receipt=$stand/.pmk-release
die() { printf '%s\n' "$*" >&2; exit 1; }
git_at() { git --git-dir="$repo" "$@"; }
verify_version() { [[ $1 =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Invalid version: $1"; }
verify_commit() { [[ $1 =~ ^[0-9a-f]{40}$ ]] || die 'Use a full commit SHA.'; }
# Archive from Git, never the mutable server checkout or the test addon directory.
unpack() { git_at archive "$1" experiments/odoo/addons | tar -x -C "$2"; }
compare_module() {
    diff -qr --no-dereference -x __pycache__ -x '*.pyc' -x '*.pyo' -x '._*' -x .DS_Store "$1" "$2"
}
verify_addons() {
    local expected=$1 module
    for module in "$expected"/pmk_*; do
        compare_module "$module" "$live/${module##*/}" || die "Production differs from Git: ${module##*/}"
    done
    for module in "$live"/pmk_*; do
        [[ -d $expected/${module##*/} ]] || die "Production module missing in Git: ${module##*/}"
    done
}
github_head() { git ls-remote --exit-code "$github" "$branch" | cut -f1; }
health() { [[ $(curl -sS --max-time 8 -o /dev/null -w '%{http_code}' https://erppark.ru/web/login) == 200 ]]; }

mode=deploy
case ${1:-} in
    --verify|--verify-release) mode=$1; shift ;;
esac
if [[ $mode == --verify && $# == 1 ]]; then
    commit=$1
elif [[ $mode == --verify-release && $# == 2 || $mode == deploy && $# == 3 ]]; then
    version=$1
    commit=$2
else
    die 'Usage: deploy.sh vX.Y.Z COMMIT pmk_a,pmk_b | deploy.sh --verify COMMIT | deploy.sh --verify-release vX.Y.Z COMMIT'
fi
verify_commit "$commit"
if [[ $mode != --verify ]]; then verify_version "$version"; fi
if [[ $mode == deploy ]]; then
    [[ $3 =~ ^pmk_[a-z0-9_]+(,pmk_[a-z0-9_]+)*$ ]] || die 'Specify PMK modules.'
    [[ $(github_head) == "$commit" ]] || die 'The commit must be the current Odoo branch tip on GitHub.'
    [[ $(git_at rev-parse "$branch") == "$commit" ]] || die 'Sync the same commit to the server Git repository.'
    git_at show "$commit:CHANGELOG.md" | grep -F "## $version — " >/dev/null || die "Missing CHANGELOG entry: $version"
    remote_tag=$(git ls-remote "$github" "refs/tags/$version")
    [[ -z $remote_tag ]] || die "Tag already published: $version"
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
unpack "$commit" "$work"
candidate=$work/experiments/odoo/addons
if [[ $mode != deploy ]]; then
    if [[ $mode == --verify-release ]]; then
        [[ -f $receipt && $(cat "$receipt") == "$version $commit" ]] || die 'No successful deployment receipt for this version.'
    fi
    verify_addons "$candidate"
    health || die 'Production login did not return HTTP 200.'
    printf 'Production addon files match %s\n' "$commit"
    exit 0
fi

exec 9>/var/lock/odoo-pmk-release.lock
flock -n 9 || die 'An Odoo deployment is already running.'
[[ ! -f $receipt || $(cut -d' ' -f1 "$receipt") != "$version" ]] || die 'Already deployed. Use release.sh --finalize.'
if [[ -f $receipt ]]; then
    read -r previous_version previous_commit < "$receipt"
else
    previous_version=$(git_at describe --tags --abbrev=0 --match 'v[0-9]*' "$commit^")
    previous_commit=$(git_at rev-parse "$previous_version^{commit}")
fi
verify_version "$previous_version"
verify_commit "$previous_commit"
git_at merge-base --is-ancestor "$previous_commit" "$commit" || die 'The release is not based on the deployed commit.'
previous_tag=$(git ls-remote "$github" "refs/tags/$previous_version" "refs/tags/$previous_version^{}" |
    awk 'NR == 1 { ref=$1 } /\^\{\}$/ { ref=$1 } END { print ref }')
[[ $previous_tag == "$previous_commit" ]] || die 'Publish the currently deployed release tag first.'
mkdir "$work/before"
unpack "$previous_commit" "$work/before"
before=$work/before/experiments/odoo/addons
verify_addons "$before"
IFS=, read -r -a modules <<< "$3"
for module in "${modules[@]}"; do
    [[ -f $candidate/$module/__manifest__.py ]] || die "Module not in Git: $module"
    compare_module "$candidate/$module" "$stage/$module" || die "Test this exact module build on stage: $module"
done
for directory in "$candidate"/pmk_*; do
    module=${directory##*/}
    case ",$3," in
        *",$module,"*) ;;
        *) compare_module "$directory" "$live/$module" || die "Include the changed module: $module" ;;
    esac
done
for directory in "$before"/pmk_*; do
    [[ -d $candidate/${directory##*/} ]] || die "Module removal requires a separate migration: ${directory##*/}"
done
installed_modules() {
    (cd "$stand" && docker compose exec -T db psql -X -U odoo -d odoo -Atc \
        "SELECT name FROM ir_module_module WHERE state='installed' AND name LIKE 'pmk_%' ORDER BY name")
}
installed=$(installed_modules)
updates=()
installs=()
for module in "${modules[@]}"; do
    if grep -Fxq "$module" <<< "$installed"; then updates+=("$module")
    elif [[ -d $before/$module ]]; then die "Previously deployed module is not installed: $module"
    else installs+=("$module")
    fi
done
join_modules() { local IFS=,; echo "$*"; }
args=()
if (( ${#updates[@]} )); then args+=(-u "$(join_modules "${updates[@]}")"); fi
if (( ${#installs[@]} )); then args+=(-i "$(join_modules "${installs[@]}")"); fi

cd "$stand"
backup=$(mktemp -d "/opt/backups/odoo/before-$version.XXXXXX")
docker compose exec -T db pg_dump -Fc -U odoo odoo > "$backup/odoo.dump"
test -s "$backup/odoo.dump"
docker compose exec -T db pg_restore -l < "$backup/odoo.dump" > "$backup/toc"
grep -q 'TABLE DATA.*sale_order ' "$backup/toc"
mkdir "$backup/addons"
for module in "${modules[@]}"; do
    if [[ -d $live/$module ]]; then cp -a "$live/$module" "$backup/addons/"; fi
done
printf 'Verified backup: %s\n' "$backup"
[[ $(github_head) == "$commit" ]] || die 'GitHub branch changed during preparation.'

updated=0
recover() {
    local code=$?
    if (( code != 0 )); then
        if (( ! updated )); then
            for module in "${modules[@]}"; do
                if [[ -d $backup/addons/$module ]]; then
                    rsync -a --delete "$backup/addons/$module/" "$live/$module/"
                elif [[ -d $live/$module ]]; then
                    mv "$live/$module" "$backup/failed-$module"
                fi
            done
        fi
        docker compose start odoo >/dev/null || true
        printf 'Deployment unfinished. Backup and logs: %s\n' "$backup" >&2
    fi
    rm -rf "$work"
    exit "$code"
}
trap recover EXIT
docker compose stop odoo
for module in "${modules[@]}"; do
    mkdir -p "$live/$module"
    rsync -a --delete --chmod=a+rX "$candidate/$module/" "$live/$module/"
done
if ! docker compose run --rm --no-deps -T odoo odoo -d odoo "${args[@]}" \
    --stop-after-init --no-http --max-cron-threads=0 > "$backup/update.log" 2>&1; then
    grep -E 'ERROR|CRITICAL|Error:' "$backup/update.log" | tail -20 >&2 || true
    die 'Odoo module update failed.'
fi
updated=1
installed=$(installed_modules)
for module in "${modules[@]}"; do
    grep -Fxq "$module" <<< "$installed" || die "Module did not install: $module"
done
docker compose exec -T db psql -X -U odoo -d odoo -v ON_ERROR_STOP=1 -qtAc \
    "DELETE FROM ir_attachment WHERE url LIKE '/web/assets/%';"
docker compose start odoo
for _ in {1..25}; do
    if health; then break; fi
    sleep 2
done
health || die 'Production login did not return HTTP 200.'
verify_addons "$candidate"
printf '%s %s\n' "$version" "$commit" > "$work/receipt"
install -m 0600 "$work/receipt" "$receipt.new"
mv "$receipt.new" "$receipt"
printf 'Deployed and verified %s (%s).\n' "$version" "$commit"
