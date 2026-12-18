#!/usr/bin/env bash
# Execução diária do ops-report, chamada pelo cron. Funciona de qualquer pasta:
# entra na raiz do projeto (a pasta acima de scripts/) antes de tudo.
set -euo pipefail
umask 077

agora() { date -u +%Y-%m-%dT%H:%M:%SZ; }
registrar() { echo "$(agora) run_daily: $*"; }
avisar() { echo "$(agora) run_daily: $*" >&2; }

principal() {
    local raiz
    raiz="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
    cd -- "$raiz"
    if [[ -L data || (-e data && ! -d data) ]]; then
        avisar "data/ precisa ser uma pasta, não link nem arquivo"
        return 1
    fi
    mkdir -p -m 700 data
    if [[ -L data/.run.lock ]]; then
        avisar "data/.run.lock é link; nada foi feito"
        return 1
    fi
    exec 9>>data/.run.lock
    if ! flock -n 9; then
        avisar "outra execução em andamento; nada foi feito"
        return 1
    fi
    # shellcheck source=/dev/null
    source .venv/bin/activate
    local codigo=0
    python -m ops_report executar "$@" || codigo=$?
    registrar "executar terminou com código $codigo"
    return "$codigo"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    principal "$@"
fi
