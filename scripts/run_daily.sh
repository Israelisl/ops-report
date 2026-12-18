#!/usr/bin/env bash
# Execução diária do ops-report, chamada pelo cron. Funciona de qualquer pasta:
# entra na raiz do projeto (a pasta acima de scripts/) antes de tudo.
set -euo pipefail
umask 077

DIAS_SAIDA=30
# Nome de pasta no formato do run_id, por exemplo 20261218T060000Z-ab12cd34.
D='[0-9]'
H='[0-9a-f]'
PADRAO_RUN_ID="$D$D$D$D$D$D$D${D}T$D$D$D$D$D${D}Z-$H$H$H$H$H$H$H$H"

agora() { date -u +%Y-%m-%dT%H:%M:%SZ; }
registrar() { echo "$(agora) run_daily: $*"; }
avisar() { echo "$(agora) run_daily: $*" >&2; }

# Apaga as pastas de execução com mais de DIAS_SAIDA dias. Só pastas comuns
# com nome de run_id, no primeiro nível: o find não segue link (-P), então um
# link com esse nome não é pasta para ele, e o rm -r apaga links de dentro sem
# entrar no alvo.
limpar_saidas() {
    local saida="${1:-}"
    if [[ -z "$saida" ]]; then
        avisar "pasta de saída vazia; limpeza abortada"
        return 1
    fi
    if [[ -L "$saida" || ! -d "$saida" ]]; then
        avisar "pasta de saída ausente ou link; limpeza abortada"
        return 1
    fi
    find -P "$saida" -mindepth 1 -maxdepth 1 -type d -name "$PADRAO_RUN_ID" \
        -mtime +"$DIAS_SAIDA" -exec rm -r -- {} +
}

principal() {
    if [[ "$(id -u)" -eq 0 ]]; then
        avisar "não rode como root"
        return 1
    fi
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
    limpar_saidas "$raiz/data/output" || avisar "saídas antigas não foram apagadas"
    return "$codigo"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    principal "$@"
fi
