#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.hub.yml}"
ENV_FILE="${ENV_FILE:-.env}"

compose() {
    docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

need_env() {
    if [ ! -f "$ENV_FILE" ]; then
        echo "Fichier ${ENV_FILE} absent. Copiez .env.example en .env puis adaptez les valeurs."
        echo "  cp .env.example .env"
        exit 1
    fi
}

usage() {
    cat <<'EOF'
Usage : ./docker-ops.sh <commande>

Commandes :
  up        Télécharger l'image et démarrer web, cron et PostgreSQL
  down      Arrêter et supprimer les conteneurs (volumes conservés)
  restart   Redémarrer les conteneurs
  update    Télécharger la nouvelle image et redémarrer
  status    Afficher l'état des services
  logs      Suivre les journaux (ex. ./docker-ops.sh logs web)
  health    Vérifier que l'application répond
  admin     Créer un super-utilisateur Django
  migrate   Appliquer les migrations Django
  shell     Ouvrir le shell Django
  db        Ouvrir psql dans le conteneur PostgreSQL
  backup    Sauvegarder la base et les médias dans backups/
  restore-db <fichier.sql>       Restaurer une sauvegarde SQL
  restore-media <fichier.tar.gz> Restaurer une sauvegarde des médias
  config    Afficher la configuration Docker Compose résolue
EOF
}

cmd="${1:-help}"
if [ $# -gt 0 ]; then
    shift
fi

case "$cmd" in
    up|start)
        need_env
        compose pull
        compose up -d
        compose ps
        ;;
    down|stop)
        compose down
        ;;
    restart)
        need_env
        compose restart
        compose ps
        ;;
    update)
        need_env
        compose pull
        compose up -d
        compose ps
        ;;
    status|ps)
        compose ps
        ;;
    logs)
        compose logs -f --tail=200 "$@"
        ;;
    health)
        need_env
        compose exec -T web python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/gestion/', timeout=5); print('Application OK')"
        ;;
    admin|superuser)
        need_env
        compose exec web python manage.py createsuperuser
        ;;
    migrate)
        need_env
        compose exec web python manage.py migrate
        ;;
    shell)
        need_env
        compose exec web python manage.py shell
        ;;
    db)
        need_env
        compose exec db sh -c 'psql -U "$POSTGRES_USER" "$POSTGRES_DB"'
        ;;
    backup)
        need_env
        mkdir -p backups
        STAMP="$(date +%Y%m%d_%H%M%S)"
        compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > "backups/db_${STAMP}.sql"
        compose exec -T web tar czf - -C /app/media . > "backups/media_${STAMP}.tar.gz"
        echo "Sauvegardes créées :"
        echo "  backups/db_${STAMP}.sql"
        echo "  backups/media_${STAMP}.tar.gz"
        ;;
    restore-db)
        need_env
        if [ $# -lt 1 ] || [ ! -f "$1" ]; then
            echo "Indiquez un fichier SQL existant : ./docker-ops.sh restore-db backups/db_xxx.sql"
            exit 1
        fi
        compose exec -T db sh -c 'psql -U "$POSTGRES_USER" "$POSTGRES_DB"' < "$1"
        echo "Restauration SQL terminée."
        ;;
    restore-media)
        need_env
        if [ $# -lt 1 ] || [ ! -f "$1" ]; then
            echo "Indiquez une archive existante : ./docker-ops.sh restore-media backups/media_xxx.tar.gz"
            exit 1
        fi
        compose exec -T web tar xzf - -C /app/media < "$1"
        echo "Restauration des médias terminée."
        ;;
    config)
        compose config
        ;;
    help|-h|--help)
        usage
        ;;
    *)
        usage
        exit 1
        ;;
esac
