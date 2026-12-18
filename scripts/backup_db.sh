#!/usr/bin/env bash
# Backup diário do banco do histórico, chamado pelo cron. Funciona de qualquer
# pasta: entra na raiz do projeto (a pasta acima de scripts/) antes de tudo.
set -euo pipefail
umask 077

DIAS_BACKUP=14
BANCO=data/ops-report.db
PASTA=backups
D='[0-9]'
PADRAO_BACKUP="ops-$D$D$D$D-$D$D-$D$D.db"
# Global: o trap de saída roda fora da função, onde um local já não existe.
temporario=""

agora() { date -u +%Y-%m-%dT%H:%M:%SZ; }
registrar() { echo "$(agora) backup_db: $*"; }
avisar() { echo "$(agora) backup_db: $*" >&2; }

principal() {
    if [[ "$(id -u)" -eq 0 ]]; then
        avisar "não rode como root"
        return 1
    fi
    local raiz
    raiz="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
    cd -- "$raiz"
    # O sqlite3 cria um banco vazio se o arquivo não existir: confere antes.
    if [[ -L "$BANCO" || ! -f "$BANCO" ]]; then
        avisar "banco ausente ou link; nada foi copiado"
        return 1
    fi
    if [[ -L "$PASTA" || (-e "$PASTA" && ! -d "$PASTA") ]]; then
        avisar "$PASTA/ precisa ser uma pasta, não link nem arquivo"
        return 1
    fi
    mkdir -p -m 700 "$PASTA"
    chmod 700 "$PASTA"
    if [[ -L "$PASTA/.backup.lock" ]]; then
        avisar "$PASTA/.backup.lock é link; nada foi feito"
        return 1
    fi
    exec 9>>"$PASTA/.backup.lock"
    if ! flock -n 9; then
        avisar "outra execução em andamento; nada foi feito"
        return 1
    fi

    local destino
    destino="$PASTA/ops-$(date -u +%Y-%m-%d).db"
    # Nome aleatório criado em 0600; o mv troca o nome final de uma vez e, se
    # ele for um link, troca o link em vez de escrever no alvo.
    temporario="$(mktemp "$PASTA/.ops-XXXXXXXX.tmp")"
    trap '[[ -n "$temporario" ]] && rm -f -- "$temporario"' EXIT
    sqlite3 "$BANCO" ".backup '$temporario'"
    if [[ "$(sqlite3 "$temporario" 'PRAGMA quick_check;')" != "ok" ]]; then
        avisar "backup gravado não passou no quick_check; descartado"
        return 1
    fi
    mv -fT -- "$temporario" "$destino"
    trap - EXIT
    registrar "backup gravado em $destino"

    find -P "$PASTA" -mindepth 1 -maxdepth 1 -type f -name "$PADRAO_BACKUP" \
        -mtime +"$DIAS_BACKUP" -delete
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    principal "$@"
fi
