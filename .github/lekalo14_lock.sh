#!/usr/bin/env bash
# Замок архитектуры: код обязан проходить `.lekalo14/`, а сами правила — не становиться мягче.
# Зовут обе дороги выкладки: `.github/workflows/deploy.yml` и `deploy.sh`.
#
# ⚠⚠ Сравниваем с последней УСПЕШНОЙ выкладкой, а не с прежним коммитом: остановленный
# коммит уже лежит в master, и следующий пуш сравнился бы с уже ослабленными правилами.
#
# ⚠ Ослабить правило может только человек: код разрешения из текста отказа он вписывает сам —
# GitHub → Settings → Secrets and variables → Actions → Variables → LEKALO14_CONSENT.
# Код годится ровно на одно изменение правил.
set -euo pipefail

LEKALO14="${LEKALO14:-lekalo14}"
REPO="${GITHUB_REPOSITORY:-vskuba/datingai}"

base="$(gh run list -R "$REPO" --workflow deploy.yml --branch master --status success -L 1 \
        --json headSha --jq '.[0].headSha // empty')"
if [ -z "$base" ]; then
    echo "Не нашёл последнюю успешную выкладку — сравнить правила не с чем, останавливаюсь." >&2
    exit 1
fi

git cat-file -e "$base^{commit}" 2>/dev/null || git fetch -q --depth=1 origin "$base"
"$LEKALO14" check --base "$base" --deploy "${1:-$0}"
