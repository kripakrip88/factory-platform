#!/usr/bin/env bash
# Run from a checkout on the Mac. The server independently checks GitHub before deploying.
set -euo pipefail

github=https://github.com/kripakrip88/factory-platform.git
server_repo=odoo-new:/opt/git/factory-platform.git
branch=refs/heads/feature/experiment-carbon
server_command='bash /opt/factory-platform/experiments/odoo/deploy.sh'
cd "$(dirname "$0")"
mode=deploy
if [[ ${1:-} == --finalize ]]; then
    mode=finalize
    shift
fi
if [[ $# != 2 && $# != 3 ]]; then
    echo 'Usage: release.sh vX.Y.Z COMMIT pmk_a,pmk_b | release.sh --finalize vX.Y.Z COMMIT' >&2
    exit 2
fi

version=$1
commit=$(git rev-parse --verify --end-of-options "$2^{commit}")
modules=${3:-}
if [[ ! $version =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ || ! $commit =~ ^[0-9a-f]{40}$ ]]; then
    echo 'Expected a release version and a commit.' >&2
    exit 2
fi
tag="refs/tags/$version"
if git show-ref --verify --quiet "$tag"; then
    [[ $(git rev-parse "$tag^{commit}") == "$commit" && $(git cat-file -t "$tag") == tag ]] ||
        { echo "Local $version must be an annotated tag for the release commit." >&2; exit 1; }
fi
remote_commit() {
    git ls-remote "$1" "$tag" "$tag^{}" |
        awk -v tag="$tag" '$2 == tag { base=$1 } $2 == tag "^{}" { peeled=$1 } END { print (peeled ? peeled : base) }'
}
github_tag=$(remote_commit "$github")
server_tag=$(remote_commit "$server_repo")
if [[ ( -n $github_tag && $github_tag != "$commit" ) || ( -n $server_tag && $server_tag != "$commit" ) ]]; then
    echo "$version already refers to another commit." >&2
    exit 1
fi
if [[ $mode == deploy ]]; then
    if [[ ! $modules =~ ^pmk_[a-z0-9_]+(,pmk_[a-z0-9_]+)*$ || -n $github_tag || -n $server_tag ]]; then
        echo 'Use a new tag and an explicit comma-separated list of PMK modules.' >&2
        exit 2
    fi
    github_head=$(git ls-remote --exit-code "$github" "$branch" | cut -f1)
    if [[ $github_head != "$commit" ]]; then
        echo "Publish $commit to $branch on GitHub before deploying." >&2
        exit 1
    fi
    git push "$server_repo" "$commit:$branch"
    ssh odoo-new "$server_command $version $commit $modules"
else
    [[ -z $modules ]] || { echo '--finalize takes no module list.' >&2; exit 2; }
fi

# The receipt is recorded only after the module update, health check and file verification.
ssh odoo-new "$server_command --verify-release $version $commit"

if ! git show-ref --verify --quiet "$tag"; then
    if [[ -n $github_tag ]]; then
        git fetch --no-tags "$github" "$tag:$tag"
    elif [[ -n $server_tag ]]; then
        git fetch --no-tags "$server_repo" "$tag:$tag"
    else
        git tag -a "$version" "$commit" -m "Odoo $version"
    fi
fi
[[ $(git cat-file -t "$tag") == tag ]] || { echo "Expected an annotated tag: $version." >&2; exit 1; }
git push "$github" "$tag:$tag"
git push "$server_repo" "$tag:$tag"
[[ $(remote_commit "$github") == "$commit" && $(remote_commit "$server_repo") == "$commit" ]]
ssh odoo-new "$server_command --verify-release $version $commit"
printf 'Verified %s on GitHub and production at %s\n' "$version" "$commit"
