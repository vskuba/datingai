#!/bin/sh
# Убрать из .clacoto/core то, чего нет в выложенной версии общего слоя.
#
# Выкладка копирует файлы поверх прежних и сама ничего не удаляет. Опись приезжает с кодом
# (.clacoto/core.list). Лишнее не стирается, а переезжает в .clacoto/core.stale/<время>.
# Переносит контейнер: кэш Python внутри папок принадлежит root.
#   sh scripts/deploy_core_clean.sh <сервис compose>
set -eu
[ -s .clacoto/core.list ] || { echo "нет описи .clacoto/core.list — не трогаю"; exit 1; }
docker compose run --rm --no-deps -T "$1" sh -eu -c '
    cd /app/.clacoto/core
    grep -qx README.md ../core.list    # опись точно от слоя, а не пустышка
    to=../core.stale/$(date +%Y%m%d-%H%M%S)
    for f in * .[!.]*; do
        [ -e "$f" ] || continue
        case "$f" in .git|__pycache__) continue ;; esac
        grep -qxF -- "$f" ../core.list && continue
        mkdir -p "$to"
        mv -- "$f" "$to/"
        echo "  убрано: $f"
    done'
