#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

IMAGE="${DOCKERHUB_USER:-CHANGE_ME}/devia-gestion"
PLATFORMS="${PLATFORMS:-linux/amd64,linux/arm64}"
COMPOSE_FILE="docker-compose.hub.yml"

usage() {
    cat <<'EOF'
Usage :
  export DOCKERHUB_USER=moncompte
  ./deploy-hub.sh --publish 1.0.0
  ./deploy-hub.sh

Sans option, le script télécharge l'image de docker-compose.hub.yml et démarre
l'application. Le fichier .env doit exister.
EOF
}

if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
    usage
    exit 0
fi

if [ "${1:-}" = "--publish" ]; then
    if [ "$IMAGE" = "CHANGE_ME/devia-gestion" ]; then
        echo "Définissez DOCKERHUB_USER avant de publier : export DOCKERHUB_USER=moncompte"
        exit 1
    fi
    TAG="${2:-latest}"
    docker login
    docker buildx create --name deiva-builder --driver docker-container --use 2>/dev/null \
        || docker buildx use deiva-builder
    docker buildx inspect --bootstrap >/dev/null
    docker buildx build \
        --platform "$PLATFORMS" \
        -t "docker.io/${IMAGE}:${TAG}" \
        -t "docker.io/${IMAGE}:latest" \
        --push .
    docker buildx imagetools inspect "docker.io/${IMAGE}:${TAG}"
    exit 0
fi

if [ ! -f .env ]; then
    echo "Fichier .env absent. Copiez .env.example en .env puis adaptez les valeurs."
    echo "  cp .env.example .env"
    exit 1
fi

docker compose --env-file .env -f "$COMPOSE_FILE" pull
docker compose --env-file .env -f "$COMPOSE_FILE" up -d
docker compose --env-file .env -f "$COMPOSE_FILE" ps
