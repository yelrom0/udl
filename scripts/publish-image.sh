#!/usr/bin/env bash
# Works out an image run's tags and publishes it without ever replacing a published commit.
#
# The workflow calls:
#   tags     the immutable tags to build and push (the commit SHA, and a v* tag's version)
#   prepare  check whether the commit is already in the registry; if so, skip the build and
#            move latest to it when it is main's newest commit and latest points elsewhere
#   push     push the immutable tags, then move latest if the commit is main's newest now
#
# A registry error other than "not found" fails the run. A published commit's tag never changes.
set -euo pipefail

IMAGE=${IMAGE:?IMAGE must be set}
REF=${GITHUB_REF:-}
COMMIT=$(git rev-parse HEAD)

tag_names() {
	printf '%s:%s\n' "$IMAGE" "$COMMIT"
	if [[ "$REF" == refs/tags/v* ]]; then
		local name=${GITHUB_REF_NAME:-${REF#refs/tags/}}
		printf '%s:%s\n' "$IMAGE" "$name"
	fi
}

main_commit() {
	git ls-remote origin refs/heads/main | awk 'NR == 1 { print $1 }'
}

# 0 when the image exists, 1 when the registry says "not found", and a failure for any other
# registry error.
image_exists() {
	local ref=$1 output
	if output=$(docker buildx imagetools inspect "$ref" 2>&1); then
		return 0
	fi
	if grep -qi 'not found' <<<"$output"; then
		return 1
	fi
	echo "publish-image: registry error inspecting $ref: $output" >&2
	exit 1
}

digest_of() {
	docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "$1"
}

move_latest_if_needed() {
	local main
	main=$(main_commit)
	if [ -z "$main" ] || [ "$COMMIT" != "$main" ]; then
		return 0
	fi
	if image_exists "$IMAGE:latest"; then
		local target latest
		target=$(digest_of "$IMAGE:$COMMIT")
		latest=$(digest_of "$IMAGE:latest")
		if [ "$target" = "$latest" ]; then
			echo "publish-image: latest already points to $COMMIT"
			return 0
		fi
	fi
	echo "publish-image: moving latest to $COMMIT"
	docker buildx imagetools create --tag "$IMAGE:latest" "$IMAGE:$COMMIT"
}

cmd_tags() {
	tag_names
}

cmd_prepare() {
	local exists=false
	if image_exists "$IMAGE:$COMMIT"; then
		exists=true
		echo "publish-image: $IMAGE:$COMMIT is already published; skipping build and push"
		move_latest_if_needed
	fi
	if [ -n "${GITHUB_OUTPUT:-}" ]; then
		echo "exists=$exists" >>"$GITHUB_OUTPUT"
	fi
}

cmd_push() {
	if image_exists "$IMAGE:$COMMIT"; then
		echo "publish-image: $IMAGE:$COMMIT is already published; skipping push"
		move_latest_if_needed
		return 0
	fi
	local name
	while IFS= read -r name; do
		docker push "$name"
	done < <(tag_names)
	local main
	main=$(main_commit)
	if [ -n "$main" ] && [ "$COMMIT" = "$main" ]; then
		docker tag "$IMAGE:$COMMIT" "$IMAGE:latest"
		docker push "$IMAGE:latest"
	fi
}

case "${1:-}" in
tags) cmd_tags ;;
prepare) cmd_prepare ;;
push) cmd_push ;;
*)
	echo "usage: $0 {tags|prepare|push}" >&2
	exit 2
	;;
esac
