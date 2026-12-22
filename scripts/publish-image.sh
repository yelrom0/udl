#!/usr/bin/env bash
# Works out an image run's tags and publishes it without ever replacing a published commit.
#
# The workflow calls:
#   tags     the immutable tags to build and push (the commit SHA, and a v* tag's version)
#   prepare  check whether the commit is already in the registry; if so, skip the build, make a
#            version tag's name from it, and move latest when this is a run on main for main's
#            newest commit
#   push     push the immutable tags, then make a version tag's name if needed, and move latest
#            only on a run on main when the commit is main's newest now
#
# A registry error other than "<ref>: not found" fails the run. A published commit's tag never
# changes; a version tag that already points at another digest fails the run.
set -euo pipefail

IMAGE=${IMAGE:?IMAGE must be set}
REF=${GITHUB_REF:-}
COMMIT=$(git rev-parse HEAD)

version_tag_name() {
	if [[ "$REF" == refs/tags/v* ]]; then
		printf '%s\n' "${GITHUB_REF_NAME:-${REF#refs/tags/}}"
	fi
}

tag_names() {
	printf '%s:%s\n' "$IMAGE" "$COMMIT"
	local name
	name=$(version_tag_name)
	if [ -n "$name" ]; then
		printf '%s:%s\n' "$IMAGE" "$name"
	fi
}

main_commit() {
	git ls-remote origin refs/heads/main | awk 'NR == 1 { print $1 }'
}

# 0 when the image exists, 1 when the registry says "<ref>: not found" at the end of a line, and
# a failure for any other registry error.
image_exists() {
	local ref=$1 output line
	if output=$(docker buildx imagetools inspect "$ref" 2>&1); then
		return 0
	fi
	while IFS= read -r line; do
		if [[ "$line" == *"$ref: not found" ]]; then
			return 1
		fi
	done <<<"$output"
	echo "publish-image: registry error inspecting $ref: $output" >&2
	exit 1
}

digest_of() {
	docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "$1"
}

ensure_version_tag() {
	local name
	name=$(version_tag_name)
	if [ -z "$name" ]; then
		return 0
	fi
	local version="$IMAGE:$name"
	if image_exists "$version"; then
		local target current
		target=$(digest_of "$IMAGE:$COMMIT")
		current=$(digest_of "$version")
		if [ "$target" != "$current" ]; then
			echo "publish-image: $version already points to a different digest than $IMAGE:$COMMIT" >&2
			exit 1
		fi
		return 0
	fi
	echo "publish-image: tagging $version from $IMAGE:$COMMIT"
	docker buildx imagetools create --tag "$version" "$IMAGE:$COMMIT"
}

move_latest_if_needed() {
	if [[ "$REF" != refs/heads/main ]]; then
		return 0
	fi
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
		ensure_version_tag
		move_latest_if_needed
	fi
	if [ -n "${GITHUB_OUTPUT:-}" ]; then
		echo "exists=$exists" >>"$GITHUB_OUTPUT"
	fi
}

cmd_push() {
	if image_exists "$IMAGE:$COMMIT"; then
		echo "publish-image: $IMAGE:$COMMIT is already published; skipping push"
		ensure_version_tag
		move_latest_if_needed
		return 0
	fi
	local name
	while IFS= read -r name; do
		if [ "$name" = "$IMAGE:$COMMIT" ]; then
			docker push "$name"
		elif image_exists "$name"; then
			local target current
			target=$(digest_of "$IMAGE:$COMMIT")
			current=$(digest_of "$name")
			if [ "$target" != "$current" ]; then
				echo "publish-image: $name already points to a different digest than $IMAGE:$COMMIT" >&2
				exit 1
			fi
		else
			docker push "$name"
		fi
	done < <(tag_names)
	if [[ "$REF" == refs/heads/main ]]; then
		local main
		main=$(main_commit)
		if [ -n "$main" ] && [ "$COMMIT" = "$main" ]; then
			docker tag "$IMAGE:$COMMIT" "$IMAGE:latest"
			docker push "$IMAGE:latest"
		fi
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
