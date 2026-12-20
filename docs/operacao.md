# Operação

[Voltar ao README](../README.md)

## Health check

Mede CPU, memória e disco com `psutil` e manda um e-mail de alerta, pelo mesmo SMTP do relatório, quando algum valor passa do limite:

```bash
python -m ops_report.health
```

| Variável | Padrão | Alerta quando |
|---|---|---|
| `HEALTH_CPU_MAX` | 80 | o uso de CPU passa do valor |
| `HEALTH_MEMORIA_MAX` | 90 | o uso de memória passa do valor |
| `HEALTH_DISCO_LIVRE_MIN` | 20 | o espaço livre do disco fica abaixo do valor |

Os limites são percentuais de 0 a 100, com até duas casas decimais. Sinal, `nan`, `inf`, notação científica e texto são recusados antes da medição, e a mensagem cita só o nome da variável. Um valor igual ao limite não gera alerta.

- A CPU é medida num intervalo de 1 s.
- O disco medido é sempre a raiz (`/`), um caminho fixo no código.
- Um alerta igual ao anterior (mesmas métricas fora do limite) não é reenviado antes de 1 hora. O horário do último envio fica em `data/health_estado.json`, com permissão `0600`, e só é gravado quando o e-mail sai. Se esse arquivo estiver ilegível, adulterado, com permissão aberta ou com horário no futuro, ele é ignorado e o alerta é enviado.

O comando termina com código 0 quando tudo está ok, 1 em alerta, falha de medição ou configuração inválida.

## Execução diária

```bash
python -m ops_report gerar
python -m ops_report executar
```

O `executar` roda o fluxo inteiro, nesta ordem: confere o `.env`, faz o health check (com alerta por e-mail se passar do limite), valida o CSV, analisa o log, processa as fotos das entregas válidas, gera o PDF, envia o PDF por e-mail e grava o resumo. Os caminhos são relativos à pasta atual: rode da raiz do projeto.

| Opção | Padrão | Efeito |
|---|---|---|
| `--env ARQUIVO` | `.env` da raiz do projeto | Arquivo de configuração |
| `--nivel-log NÍVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` ou `ERROR` |

`data/` precisa ser do próprio usuário e fechada (`0700`); `logs/` e `output/` não podem ter escrita para grupo ou outros. Se `data/` já existir aberta (por exemplo, criada à mão com `0755`), `gerar` e `executar` saem com código 1 e pedem `chmod 700 data`; nada é alterado sozinho.

Cada execução recebe um `run_id` novo (horário UTC e 8 dígitos hexadecimais aleatórios), que nunca vem de fora. A saída fica numa pasta só dela:

```
data/output/<run_id>/
├── imagens/               fotos reduzidas
│   └── miniaturas/
├── relatorio-AAAA-MM-DD-<run_id>.pdf
└── resumo-<run_id>.json
```

O resumo traz o `run_id`, início e fim em UTC (ISO 8601), as contagens (entregas, válidas, rejeitadas, falhas técnicas, fotos processadas e recusadas), o status, os avisos e os números do health check. Nenhum texto do CSV entra no resumo. PDF, resumo e log são gravados em `0600`, e o PDF e o resumo de forma atômica.

| Código | Status no resumo | Quando |
|---|---|---|
| `0` | `concluido` ou `concluido_com_avisos` | Sem rejeições |
| `1` | `falha` | Configuração inválida, CSV ausente ou ilegível, pasta de saída recusada, resumo não gravado ou outra execução em andamento (essa sai sem resumo) |
| `2` | `concluido_com_rejeicoes` | Alguma linha rejeitada, linha com falha técnica ou foto recusada |

Falha no e-mail, no health check (`psutil`), no envio do alerta de saúde, na análise do log, na pasta das fotos ou no PDF não derruba a execução: vira um aviso no log e no resumo, e o status passa a `concluido_com_avisos`.

Duas execuções ao mesmo tempo não são permitidas: o `executar` segura a trava `data/.executar.trava` do início ao fim, e a segunda instância sai com código 1 antes de criar log ou saída. Sem a trava, as duas rotacionariam o mesmo log, e as linhas escritas num arquivo que a outra já apagou se perderiam.

O log vai para o console e para `data/logs/ops-report.log`, com o `run_id` e o horário UTC em toda linha. A última linha de cada execução é `execução terminada: status <status>, <N> aviso(s)`. O arquivo é rotacionado a cada 1 MiB, guardando 5 anteriores, todos em `0600`. Valores do CSV aparecem escapados (`%r`), então uma quebra de linha no dado não cria uma linha falsa no log. Senha e texto de resposta do servidor nunca vão para o log.

### `scripts/run_daily.sh`

É o que o cron chama. Funciona de qualquer pasta, porque entra na raiz do projeto (a pasta acima de `scripts/`) antes de tudo:

```bash
/caminho/do/ops-report/scripts/run_daily.sh
```

- usa `set -euo pipefail` e `umask 077`, recusa rodar como root e cria `data/` em `0700`;
- segura `data/.run.lock` com `flock -n`: se outra execução estiver em andamento, sai com código 1 sem fazer nada; se o lock ou `data/` forem link, também;
- ativa o `.venv`, roda o `executar` com os argumentos recebidos, registra o código de saída e termina com esse mesmo código;
- se `data/logs/cron.log` passar de 1 MiB, renomeia para `cron.log.1` (substituindo o anterior, sem seguir link); o cron abre um log novo na execução seguinte;
- apaga de `data/output/` as pastas de execução com mais de 30 dias. Só pastas com nome no formato do `run_id` entram; links, arquivos e pastas com outro nome ficam intactos, e nenhum link é seguido.

## Preparação da máquina com Ansible

`ansible/playbook.yml` descreve o estado desejado da máquina e o aplica nela mesma. Rodar de novo não muda nada que já esteja certo: a segunda execução termina com `changed=0`.

```bash
sudo apt install ansible ansible-lint
ansible-playbook -i ansible/inventario.ini ansible/playbook.yml --check -K   # só mostra o que mudaria
ansible-playbook -i ansible/inventario.ini ansible/playbook.yml -K
ansible-lint ansible/
```

O `-K` pede a senha do `sudo`, usada só na tarefa de pacotes. O resto roda como o usuário comum, e o playbook recusa rodar como root. Em ordem, ele:

- confere os horários do `ansible/vars.yml` e recusa seguir se `data/`, alguma subpasta, `backups/`, o `.env` ou o banco forem link;
- instala `python3-venv`, `sqlite3`, `cron` e `util-linux` (`flock`) com `apt`;
- instala o `requirements.txt` no `.venv` com o módulo `pip`;
- cria `data/` em `0700`, `data/input`, `data/output` e `data/logs` em `0750` e `backups/` em `0700`;
- cria o `.env` a partir do `.env.example` só se ele não existir, mantém o arquivo em `0600` e gera `API_TOKEN`, `PAINEL_SENHA` e `PAINEL_SEGREDO` só quando estão vazios (a linha do `PAINEL_SEGREDO` é acrescentada a um `.env` mais antigo). Um valor já preenchido nunca é trocado, e essas tarefas usam `no_log`;
- mantém o banco (e os arquivos `-wal` e `-shm`) em `0600`, se ele já existir;
- confere que o serviço `cron` está habilitado e rodando;
- agenda no crontab do usuário a execução diária (`run_daily.sh`) e o backup do banco (`backup_db.sh`), com a saída das duas em `data/logs/cron.log`.

O `vars.yml` não guarda segredo, só o caminho do Python, os pacotes e os horários.

### Horários

Os horários do `vars.yml` estão em UTC (padrão: execução às 09:00 e backup às 09:30). O cron do Ubuntu não aceita `CRON_TZ` e lê o horário no fuso do sistema, então o playbook converte pelo deslocamento atual da máquina (09:00 UTC vira `0 6 * * *` em `America/Sao_Paulo`). Num fuso com horário de verão, rode o playbook de novo depois da troca. Cada tarefa roda com `TZ=UTC` e `umask 077`, e a trava `flock` fica dentro dos scripts.

```bash
crontab -l                         # as duas tarefas, marcadas com "#Ansible: ops-report"
systemctl status cron              # habilitado e ativo; o systemd o sobe no boot
tail -n 5 data/logs/cron.log
```

### Backup do banco

`scripts/backup_db.sh` copia `data/ops-report.db` para `backups/ops-AAAA-MM-DD.db` (data em UTC) com o `.backup` do `sqlite3`, que faz uma cópia consistente mesmo com a API gravando:

- usa `set -euo pipefail` e `umask 077`, recusa rodar como root e segura `backups/.backup.lock` com `flock -n`;
- sai com código 1 sem criar nada se o banco não existir ou for link, ou se `backups/` for link;
- grava num temporário de nome aleatório, confere com `PRAGMA quick_check` e só então troca o nome final. Se o nome do dia for um link, o link é trocado e o alvo não é escrito;
- mantém `backups/` em `0700` e os arquivos em `0600`, e apaga os backups com mais de 14 dias. Só arquivos com o nome `ops-AAAA-MM-DD.db` entram na limpeza.

`backups/` fica fora do Git e guarda só o histórico de execuções, com dados sintéticos. Nenhum segredo vai para o backup.

Para restaurar, pare a API e copie o backup para o lugar do banco:

```bash
install -m 600 backups/ops-2026-12-18.db data/ops-report.db
rm -f data/ops-report.db-wal data/ops-report.db-shm
```

### Rollback

Cada versão publicada recebe uma tag na `main` (`git tag -a v1.0.0 -m "..."`). Para voltar:

```bash
git checkout v0.12
ansible-playbook -i ansible/inventario.ini ansible/playbook.yml -K
```

O playbook reinstala as dependências fixadas daquela versão e mantém o `.env`, os segredos, o banco e os backups. Para voltar à versão atual, `git checkout main` e o playbook de novo.
