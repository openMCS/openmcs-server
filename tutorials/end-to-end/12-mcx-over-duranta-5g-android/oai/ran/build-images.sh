#!/usr/bin/env bash
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

# Builds tutorial 12's gNB: Duranta (OpenAirInterface RAN) at the pinned commit of its branch develop with OpenMCS's
# patches (patches/openairinterface5g/, NOTICE), built with Duranta's own Dockerfiles (ran-base, ran-build, gNB).
#   oai/ran/build-images.sh                 ->  oai-gnb:b310a6b-mcx
set -euo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
OAI_REPO=https://github.com/duranta-project/openairinterface5g
OAI_COMMIT=b310a6b5c57d14386f9ba1ceee903b12e55769c3
IMAGE=${OAI_GNB_IMAGE:-oai-gnb:b310a6b-mcx}
SRC="$HERE/src"

rm -rf "$SRC"
git init -q "$SRC"
git -C "$SRC" fetch -q --depth 1 "$OAI_REPO.git" "$OAI_COMMIT"
git -C "$SRC" checkout -q --detach FETCH_HEAD
sum=$(cat "$HERE"/patches/openairinterface5g/*.patch | sha256sum | cut -d' ' -f1)
for patch in "$HERE"/patches/openairinterface5g/*.patch; do
  git -C "$SRC" -c user.name=openMCS -c user.email=noreply@openmcx.invalid am --3way -q "$patch" \
    || { echo "patch $(basename "$patch") does not apply to $OAI_COMMIT" >&2; exit 1; }
done
{
  echo "Duranta (OpenAirInterface) gNB built by OpenMCS"
  echo "upstream: $OAI_REPO.git"
  echo "commit: $OAI_COMMIT"
  echo "patches (sha256 of all: $sum):"
  for patch in "$HERE"/patches/openairinterface5g/*.patch; do
    echo "  $(sha256sum "$patch" | cut -d' ' -f1)  $(basename "$patch")"
  done
} > "$HERE/SOURCE"
cat "$HERE/SOURCE"

# Duranta's build chain names its intermediate images ran-base:latest and ran-build:latest.
cd "$SRC"
docker build --target ran-base -t ran-base:latest -f docker/Dockerfile.base.ubuntu .
docker build --target ran-build -t ran-build:latest -f docker/Dockerfile.build.ubuntu .
docker build --target oai-gnb -t "$IMAGE-build" -f docker/Dockerfile.gNB.ubuntu .
# The license, the notices, the patches and SOURCE go into the image, with the commit and the patches' SHA-256.
cat > "$HERE/Dockerfile.package" <<EOF
FROM $IMAGE-build
COPY LICENSE NOTICE SOURCE /usr/share/doc/openmcx-oai/
COPY patches/openairinterface5g/ /usr/share/doc/openmcx-oai/patches/
LABEL org.opencontainers.image.source="$OAI_REPO" org.opencontainers.image.revision="$OAI_COMMIT" \\
      org.opencontainers.image.licenses="LicenseRef-CSSL-1.0" org.openmcx.patches.sha256="$sum"
EOF
docker build -t "$IMAGE" -f "$HERE/Dockerfile.package" "$HERE"
docker rmi "$IMAGE-build" >/dev/null
rm -f "$HERE/Dockerfile.package"
echo "built $IMAGE"
