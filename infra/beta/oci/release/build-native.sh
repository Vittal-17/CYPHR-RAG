#!/usr/bin/env bash
# Invoked explicitly with bash, including from Fish.
set -euo pipefail
umask 077

if [[ $# -lt 3 || $# -gt 4 || $1 != /* || $2 != /* || ! $3 =~ ^[a-z0-9][a-z0-9._-]{0,63}$ ]]; then
    echo "Usage: bash build-native.sh /absolute/verified-input-dir /absolute/new-output-dir release-tag [--security-arm64|--security-amd64|--r1-arm64|--r1-amd64]" >&2
    exit 2
fi
inputs=$1
output=$2
tag="cyphr-beta-api:$3"
tools_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
python=${CYPHR_BUILD_PYTHON:-python3}
unset DOCKER_HOST DOCKER_CONTEXT BUILDX_BUILDER BUILDKIT_HOST
docker=(docker --host unix:///var/run/docker.sock)

arch=arm64
machine=aarch64
metadata_dir=$tools_dir
source_dir=$tools_dir
roots=backend/requirements.txt
base_metadata=$tools_dir/python-base.json
build_contexts=()
profile_receipts=()
mode=${4:---historical}
case "$mode" in
    --security-amd64|--r1-amd64) arch=amd64; machine=x86_64 ;;
    --security-arm64|--r1-arm64|--historical) ;;
    *) exit 2 ;;
esac
if [[ "$mode" != --historical ]]; then
    source_dir="$tools_dir/security"
    metadata_dir="$source_dir/$arch/runtime"
    roots=backend/requirements-runtime.txt
fi
if [[ "$mode" == --r1-* ]]; then
    profile=$source_dir/r1
    source_dir=$profile
    metadata_dir=$profile/$arch/runtime
    base_metadata=$profile/python-base.json
    build_contexts+=(--build-context "debs=$inputs/debs")
    profile_receipts+=(security/r1/debs.json security/r1/debian-install.Dockerfile)
fi

[[ "$(uname -m)" == "$machine" ]]
engine=$("${docker[@]}" info --format '{{.OSType}}/{{.Architecture}}')
[[ "$engine" == "linux/$machine" || "$engine" == "linux/$arch" ]]
builder=$("${docker[@]}" buildx inspect default)
grep -Eq '^Driver:[[:space:]]+docker$' <<< "$builder"
options=$("${docker[@]}" buildx build --help)
grep -q -- '--resource' <<< "$options"

"$python" "$tools_dir/release.py" verify-base "$inputs/base-$arch" --architecture "$arch" --metadata "$base_metadata"
"$python" "$tools_dir/release.py" verify-wheels "$inputs/wheels" "$inputs/context/$roots" \
    --metadata-dir "$metadata_dir" --architecture "$arch"
"$python" "$tools_dir/release.py" verify-context "$inputs/context" --source "$source_dir/source.json"
if [[ "$mode" == --r1-* ]]; then
    "$python" "$profile/inputs.py" "$inputs/debs" "$arch"
fi
base_digest=$("$python" -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]]["manifest_digest"])' "$base_metadata" "$arch")
mkdir -- "$output"
"${docker[@]}" version --format '{{.Server.Version}}' > "$output/docker-version.txt"
awk '/^(Driver:|BuildKit version:|Platforms:)/' <<< "$builder" > "$output/builder.txt"
"${docker[@]}" buildx version > "$output/buildx-version.txt"
(cd -- "$tools_dir" && sha256sum "${source_dir#"$tools_dir"/}/source.json" \
    "${metadata_dir#"$tools_dir"/}/requirements.lock" "${metadata_dir#"$tools_dir"/}/wheels.json" \
    "${base_metadata#"$tools_dir"/}" "${profile_receipts[@]}") > "$output/input-metadata.sha256"

timeout 600 "${docker[@]}" buildx build --builder default --platform "linux/$arch" \
    --pull=false --network none --resource cpu-period=100000 --resource cpu-quota=100000 \
    --resource memory=1g --resource memory-swap=1g --load \
    --build-context "beta-python=oci-layout://$inputs/base-$arch@$base_digest" \
    "${build_contexts[@]}" \
    --build-context "wheels=$inputs/wheels" --build-arg PYTHON_IMAGE=beta-python \
    --iidfile "$output/image-id.txt" --metadata-file "$output/build-metadata.json" \
    -f "$inputs/context/infra/beta/oci/Dockerfile" -t "$tag" "$inputs/context"

image_id=$("${docker[@]}" image inspect "$tag" --format '{{.Id}}')
printf '%s\n' "$image_id" > "$output/local-image-id.txt"
[[ "$("${docker[@]}" image inspect "$image_id" --format '{{.Os}}/{{.Architecture}}')" == "linux/$arch" ]]
isolation=(--rm --pull never --network none --read-only --user 10001:10001
    --cap-drop ALL --security-opt no-new-privileges:true --cpus 0.5 --memory 768m --pids-limit 128)
timeout 30 "${docker[@]}" run -i "${isolation[@]}" --entrypoint python "$image_id" - imports \
    --architecture "$machine" < "$tools_dir/probe.py"
if [[ "$mode" != --historical ]]; then
    timeout 30 "${docker[@]}" run "${isolation[@]}" --entrypoint python "$image_id" -c \
        'import importlib.util; assert all(importlib.util.find_spec(name) is None for name in ("pytest", "pip", "ensurepip", "passlib"))'
fi

rc=0
timeout 30 "${docker[@]}" run "${isolation[@]}" --entrypoint uvicorn \
    -e ENVIRONMENT=production -e BETA_MODE=true -e FRONTEND_URL=https://beta.cyphr.cfd \
    "$image_id" main:app --lifespan on --workers 1 --no-access-log \
    > "$output/missing-config.log" 2>&1 || rc=$?
[[ $rc == 3 ]]
grep -q 'MONGODB_URI environment variable is not set' "$output/missing-config.log"
timeout 120 "${docker[@]}" image save --output "$output/image.tar" "$image_id"
(cd -- "$output" && sha256sum image.tar > image.tar.sha256)
