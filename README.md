# ops-report

[![CI](https://github.com/Israelisl/ops-report/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Israelisl/ops-report/actions/workflows/ci.yml)

Aplicação prática de automação Python, administração de sistemas e servidor MCP.

É uma ferramenta de linha de comando, executada todo dia, que valida dados sintéticos de entregas, gera um relatório em PDF, envia por e-mail, checa a saúde da máquina e registra cada execução numa API própria. É um projeto de estudo pessoal que aplica o conteúdo do Google IT Automation with Python Professional Certificate e dos cursos de MCP da Anthropic, sem vínculo com essas empresas nem aprovação delas.

Todos os dados do projeto (entregas, motoristas, placas, notas fiscais, fotos, logs e endereços de e-mail) são sintéticos e fictícios, criados pelo gerador ou escritos à mão para os testes. Os nomes de cidades são municípios reais, usados só como rótulo. Qualquer semelhança com pessoas, veículos ou empresas reais é coincidência.

```mermaid
flowchart LR
    cron["cron<br>run_daily.sh"] --> cli["CLI<br>executar"]
    entrada["entregas.csv<br>operacoes.log<br>imagens/"] --> cli
    cli --> saida["data/output<br>PDF, fotos e resumo"]
    cli -->|SMTP| email["E-mail com o PDF<br>e alerta de saúde"]
    cli -->|"POST /v1/reports<br>com token"| api["API Flask<br>127.0.0.1:5000"]
    api --> banco[("SQLite")]
    banco --> painel["Painel<br>histórico e envio de CSV"]
    banco --> mcp["Servidor MCP<br>somente leitura"]
    banco --> backup["backup_db.sh<br>backups/"]
```

A CLI não depende da API: sem `API_TOKEN`, ou com a API fora do ar, a execução termina do mesmo jeito.

| Relatório PDF | E-mail no Mailpit |
|---|---|
| ![Primeira página do relatório, com totais e rejeições](docs/prints/relatorio-pdf.png) | ![E-mail com o PDF em anexo, aberto no Mailpit](docs/prints/mailpit.png) |

| Painel: lista de execuções | Painel: detalhe |
|---|---|
| ![Lista de execuções com status e contagens](docs/prints/painel/01-lista-claro-1440.png) | ![Detalhe de uma execução com as rejeições](docs/prints/painel/03-detalhe-claro-1440.png) |

Os outros prints, em tema escuro e no celular, estão em [`docs/prints/painel/`](docs/prints/painel/), e a versão anterior da interface, em [`docs/prints/versoes-teste-interface/`](docs/prints/versoes-teste-interface/).

**Neste README:** [instalação](#instalação) · [primeira execução](#primeira-execução) · [execução diária](#execução-diária) · [Ansible](#preparação-da-máquina-com-ansible) · [API](#api-do-histórico) · [painel](#painel) · [MCP](#servidor-mcp) · [testes e CI](#verificações) · [segurança](#segurança) · [resposta a incidentes](#resposta-a-incidentes) · [cursos](#mapa-dos-cursos)

## Requisitos

- Linux (desenvolvido no Ubuntu 26.04)
- Python 3.14 com `venv`
- Git
- Docker com Compose, só para testar o e-mail com o Mailpit
- Ansible, só para preparar a máquina e agendar a execução

No Ubuntu 26.04, o Python 3.14 já é o do sistema:

```bash
sudo apt install git python3-venv
```

## Dependências

As diretas ficam em `requirements.in`; o `requirements.txt` traz todas, inclusive as transitivas, com versão exata e hash. Diretas:

| Pacote | Uso | Licença |
|---|---|---|
| `reportlab` | relatório PDF | BSD |
| `pillow` | imagens de comprovante | MIT-CMU |
| `psutil` | health check | BSD-3-Clause |
| `Flask` e `Jinja2` | API do histórico | BSD-3-Clause |
| `Flask-Limiter` | limite de requisições da API | MIT |
| `limits` | limite de PDFs e de envios por minuto no painel | MIT |
| `requests` | envio do resumo à API | Apache-2.0 |
| `waitress` | servidor da API e do painel | ZPL-2.1 |
| `mcp` | servidor MCP do histórico | MIT |

O painel não tem dependência de front-end além das fontes, servidas de `ops_report/web/static/fonts/`, com o texto de cada licença em `OFL-*.txt` na mesma pasta:

| Fonte | Uso | Licença | Origem (commit) |
|---|---|---|---|
| Barlow Condensed (600) | títulos | SIL OFL 1.1 | [`@fontsource/barlow-condensed`](https://www.npmjs.com/package/@fontsource/barlow-condensed/v/5.3.1) (`5.3.1`), subconjunto latino |
| DM Sans (400 e 500) | texto, rótulos e selos | SIL OFL 1.1 | [`googlefonts/dm-fonts`](https://github.com/googlefonts/dm-fonts/tree/4412393b7d2de9fe7a92064c2dce9b5af5d7fd26/Sans/fonts/webfonts) (`4412393`) |
| DM Mono | `run_id`, datas e números | SIL OFL 1.1 | [`googlefonts/dm-mono`](https://github.com/googlefonts/dm-mono/tree/57fadabfb200a77de2812540026c249dc3013077/exports) (`57fadab`), convertida |

| Arquivo | SHA-256 |
|---|---|
| `BarlowCondensed-SemiBold-Latin.woff2` | `215a93c696f442034a46fbb382958f753fda60e30490683aeea6b235fcbb2b66` |
| `DMSans-Regular.woff2` | `e66304eef6c3a7166c996a8dd9d62d8cd28b66dbd886b051cfcec5a9610e0bff` |
| `DMSans-Medium.woff2` | `40c1e37991217c956f27cc0737b3006534202ecf1005263af39c91247a31889b` |
| `DMMono-Regular.ttf` (origem, fora do repositório) | `55b4c98f123daebb3ed27947ba47b2af00554fc6284d639a540bcef5e6258ad2` |
| `DMMono-Regular-Latin.woff2` (resultado) | `a21d915ddc576514b2f408e5ee1ae939a5588e25ed4919e88906d63ec4f520b7` |

A Barlow Condensed (arquivo `files/barlow-condensed-latin-600-normal.woff2` do pacote, com o `LICENSE` dele, só renomeados) e a DM Sans são os arquivos publicados, sem alteração. A DM Mono só é publicada em TTF: o `DMMono-Regular-Latin.woff2` é a conversão do TTF oficial, reduzida aos caracteres latinos com fontTools 4.69.1 e brotli 1.2.1, que não são dependências do projeto. A licença dela não declara nome reservado de fonte, e o texto vem do [`google/fonts`](https://github.com/google/fonts/blob/ba5b6e57f9ba58c967fbe54dafb5eaa12fcc77c9/ofl/dmmono/OFL.txt), porque o repositório da fonte não o traz.

## Instalação

```bash
git clone https://github.com/Israelisl/ops-report.git
cd ops-report
python3 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements.txt -r requirements-dev.txt
cp .env.example .env
chmod 600 .env
```

O `requirements-dev.txt` só é necessário para os testes e as verificações. Com `--require-hashes`, o pip recusa qualquer pacote cujo arquivo não tenha o sha256 registrado.

Para adicionar ou atualizar uma dependência, edite o arquivo `.in` e gere os `.txt` de novo com o [pip-tools](https://pypi.org/project/pip-tools/), instalado num venv separado:

```bash
pip-compile --generate-hashes --strip-extras requirements.in
pip-compile --generate-hashes --strip-extras --allow-unsafe requirements-dev.in
```

## Primeira execução

O `.env.example` já aponta para o Mailpit local, então nenhum e-mail sai da máquina:

```bash
docker compose up -d
python -m ops_report gerar
python -m ops_report executar
```

O comando termina com código `2`, porque os dados gerados têm erros de propósito. O PDF e o resumo ficam em `data/output/<run_id>/`, e o e-mail aparece em http://localhost:8025. Sem o Docker, a execução também termina, com o aviso `e-mail não enviado`.

Para ver o histórico no [painel](#painel), preencha `API_TOKEN`, `PAINEL_SENHA` e `PAINEL_SEGREDO` no `.env`, deixe `python -m ops_report.web` rodando em outro terminal e execute de novo. Para rodar todo dia, veja [Preparação da máquina com Ansible](#preparação-da-máquina-com-ansible).

## Dados de entrada

Todos os dados são sintéticos. Para gerá-los em `data/input/`:

```bash
python -m ops_report gerar
```

| Opção | Padrão | Efeito |
|---|---|---|
| `--seed N` | `42` | A mesma seed gera sempre os mesmos arquivos |
| `--proporcao-erros P` | `0.1` | Fração das entregas com um erro proposital (de `0` até menos de `1`) |
| `--hostil` | desligado | Acrescenta 5 entregas com ataques simulados, para testar as defesas; sem a opção, os dados só têm erros comuns de preenchimento |

A cada execução, `data/input/` é substituída por inteiro: o conjunto novo é montado numa pasta ao lado e só entra no lugar no fim. Se a geração falhar, o conjunto anterior fica intacto. Arquivos colocados à mão em `data/input/` são apagados na geração seguinte. Se o processo for encerrado à força, as pastas temporárias `.input.antiga-*` e `.input.nova-*` ficam para trás e a próxima geração as apaga; se isso acontecer no instante da troca, `data/input/` pode ficar ausente até lá. Duas gerações ao mesmo tempo não são permitidas: a segunda sai com erro, sem apagar nada.

São gerados `entregas.csv` (200 entregas), `operacoes.log` (300 linhas) e `imagens/` (20 comprovantes em JPEG). Uma mesma foto pode comprovar mais de uma entrega.

### Contrato do `entregas.csv`

UTF-8, separado por vírgula, com cabeçalho e as colunas nesta ordem. O arquivo tem no máximo 5 MiB e 10.000 linhas de dados; campos de texto não aceitam quebra de linha nem caracteres de controle.

| Campo | Tipo | Formato e regras |
|---|---|---|
| `id` | inteiro | Sequencial, a partir de 1 |
| `data` | data | `AAAA-MM-DD`, não pode ser futura |
| `placa` | texto | Antiga (`ABC1234`) ou Mercosul (`ABC1D23`), maiúsculas e sem hífen |
| `motorista` | texto | De 2 a 60 caracteres: letras (inclusive acentuadas), espaço, ponto, hífen e apóstrofo. Começa com letra; ponto, hífen e apóstrofo só depois de uma letra (`J. Silva`, `D'Ávila`, `Ana-Maria`) |
| `origem` | texto | Cidade |
| `destino` | texto | Cidade |
| `nf` | texto | 9 dígitos, única no arquivo |
| `peso_kg` | decimal | Ponto decimal, duas casas, maior que zero |
| `valor_frete` | decimal | Em reais, ponto decimal, duas casas, maior que zero |
| `status` | texto | `entregue`, `pendente` ou `devolvida` |
| `foto_comprovante` | texto | Nome do arquivo em `imagens/`. Obrigatório se `entregue`, opcional nos outros casos |

Os erros propositais são: placa inválida, peso negativo, NF duplicada, data futura, status inválido e foto ausente.

### Formato do `operacoes.log`

```
AAAA-MM-DD HH:MM:SS NÍVEL mensagem
```

`NÍVEL` é `INFO`, `WARNING` ou `ERROR`. Nas linhas `ERROR`, a mensagem tem a forma `tipo: detalhe`.

Na análise, o log é lido linha a linha e resumido em contagem por nível, erros por tipo (os 20 mais frequentes; o resto, e todo tipo novo depois de 1.000 distintos, soma em `outros`) e erros por hora. Uma linha que foge do formato (data ou hora inexistente, nível desconhecido, caractere de controle, mais de 500 caracteres) é contada e entra entre as 5 amostras, sem interromper a leitura. Erro sem `tipo: detalhe` reconhecível é contado como `outros`. Arquivo ausente, ilegível ou acima de 5 MiB vira falha técnica no resumo, sem derrubar a execução.

### Fotos de comprovante

Cada foto citada em `foto_comprovante` é lida de `imagens/` e gravada numa pasta de saída separada, como JPEG com no máximo 1600 px no lado maior e uma miniatura de 200 px em `miniaturas/`, sempre mantendo a proporção. Áreas transparentes viram fundo branco. Os originais nunca são alterados, e a pasta de saída não pode ficar dentro da de imagens nem contê-la.

Uma foto é recusada, sem interromper as demais, quando:

- o nome foge do formato do CSV ou o caminho, depois de resolvido, sai de `imagens/` (inclusive por link simbólico);
- o arquivo não existe ou passa de 10 MiB;
- o conteúdo não é JPEG nem PNG, ou não confere com a extensão;
- a imagem tem mais de 24 milhões de pixels (checado antes de decodificar);
- os dados estão corrompidos;
- dois nomes gerariam o mesmo arquivo de saída (`a.jpg` e `a.png`).

## Relatório PDF

O relatório de cada execução se chama `relatorio-AAAA-MM-DD-<run_id>.pdf`. O `run_id` só aceita letras, dígitos, `_` e `-` (até 64 caracteres), porque entra no nome do arquivo. O PDF traz:

- cabeçalho com o `run_id` e a data;
- totais: entregas no arquivo, válidas, rejeitadas, falhas técnicas, peso total e frete total (os dois somam só as válidas);
- tabela de rejeições com linha, campo, valor e motivo (até 500; as demais são só contadas);
- resumo do log: linhas por nível, erros por tipo e por hora, linhas fora do padrão com as amostras, ou o motivo de o log não ter sido analisado;
- miniaturas dos comprovantes (até 40) e o número de fotos recusadas.

Todo texto que vem do CSV ou do log é escapado antes de virar parágrafo, então marcação como `<script>`, `<img src="file:...">` ou `<a href>` aparece como texto e nunca é interpretada. Uma miniatura ilegível é pulada com um aviso no log, sem impedir o relatório. O arquivo é gravado primeiro com o sufixo `.tmp` e só depois renomeado, para que um PDF pela metade nunca fique com o nome final.

## E-mail

O relatório é enviado por SMTP para os destinatários do `.env`. Nenhum endereço vem do CSV. Para testar sem entregar a ninguém, o `docker-compose.yml` sobe o Mailpit, que recebe as mensagens e as mostra numa página local:

```bash
docker compose up -d
python -m ops_report.mailer caminho/relatorio-AAAA-MM-DD-<run_id>.pdf
```

A mensagem aparece em http://localhost:8025. As portas 1025 (SMTP) e 8025 (página) ficam só em `127.0.0.1`.

| Variável | Regra |
|---|---|
| `SMTP_HOST` | Nome ou IPv4 do servidor. `localhost` e `127.0.0.0/8` não usam TLS; qualquer outro exige STARTTLS com certificado verificado |
| `SMTP_PORTA` | De 1 a 65535 |
| `SMTP_REMETENTE` | Um endereço, sem nome de exibição |
| `SMTP_DESTINATARIOS` | Até 10 endereços separados por vírgula |
| `SMTP_USUARIO` e `SMTP_SENHA` | Opcionais, mas vão juntos e só com TLS |

A configuração é conferida antes de qualquer envio: o `.env` precisa ser um arquivo comum do próprio usuário, com permissão `0600` (ou mais fechada), até 16 KiB, e ter todas as variáveis obrigatórias válidas. Um erro cita só o nome da variável, nunca o valor.

No envio:

- cada conexão tem timeout de 10 s;
- timeout, conexão recusada ou caída e resposta `4xx` são repetidos até 3 tentativas, com espera de 1 s e depois 2 s; autenticação recusada, certificado inválido e resposta `5xx` não são repetidos;
- o PDF passa de 10 MiB ou não é um arquivo comum: não é enviado;
- assunto com quebra de linha ou outro caractere de controle é recusado, para não abrir um cabeçalho novo;
- o log registra só o tipo do erro e o código SMTP, nunca a senha nem o texto da resposta do servidor.

Uma falha vira aviso no log e o comando termina com código 1, sem levantar exceção; configuração inválida também termina com código 1.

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

## API do histórico

API Flask que recebe e guarda o resumo de cada execução no SQLite (`data/ops-report.db`). É servida pelo `waitress` só em `127.0.0.1:5000`, com `debug` desligado:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"   # gera o token
python -m ops_report.web
```

O token vai em `API_TOKEN` no `.env`: de 32 a 256 caracteres do alfabeto de `secrets.token_urlsafe` (letras, dígitos, `-` e `_`), com pelo menos 16 caracteres diferentes. Ausente ou fraco, a API não sobe: um valor como `aaaa…` ou o token fixo dos testes é recusado. Para trocar, veja [Rotação do token e da senha](#rotação-do-token-e-da-senha).

| Rota | Token | Resposta |
|---|---|---|
| `GET /health` | não | `{"status": "ok"}` |
| `POST /v1/reports` | sim | `201` com `{"run_id": ...}`; `409` se o `run_id` já existe |
| `GET /v1/reports?limite=20&pagina=1` | sim | execuções da mais recente para a mais antiga; `limite` de 1 a 100 |

Só o usuário que roda a API é atendido. Para cada conexão, o servidor procura o socket do cliente na tabela TCP do kernel (`/proc/<pid>/net/tcp` e `tcp6`) e confere o dono. Conexão de outro usuário da máquina, ou sem dono único legível, recebe `403` antes do limite de pedidos, do token e da senha do painel: ela não gasta o limite do operador nem chega a tentar credenciais. Só Linux.

O `waitress` fecha a conexão parada por 30 s e aceita até 20 conexões abertas, cabeçalhos de até 16 KB e corpo de até 1 MB. O cabeçalho `Server` diz só `ops-report`.

Só são aceitos pedidos com o cabeçalho `Host` igual a `127.0.0.1:5000` ou `localhost:5000` (a porta configurada); qualquer outro Host, inclusive IPv6 ou sem porta, recebe `400` antes da checagem do token.

O token só é aceito no cabeçalho `Authorization: Bearer <token>`; na URL ou em outro cabeçalho, a resposta é `401`. Ele é comparado com `hmac.compare_digest` e não aparece em log nem em resposta.

O `GET` lê o banco por uma conexão só de leitura. A do `POST` só pode inserir execuções: o SQLite recusa nela alterar, apagar, mudar tabelas, `ATTACH` e `PRAGMA`.

O corpo do `POST` é JSON (`Content-Type: application/json`, até 1 MB) com estes campos, todos obrigatórios menos `arquivo`:

```json
{
  "run_id": "20261218T100000Z-0123abcd",
  "arquivo": "entregas.csv",
  "inicio": "2026-12-18T10:00:00Z",
  "fim": "2026-12-18T10:01:00Z",
  "status": "concluido_com_rejeicoes",
  "contagens": {"entregas": 3, "validas": 2, "rejeitadas": 1,
                "falhas_tecnicas": 0, "fotos_processadas": 2, "fotos_rejeitadas": 0},
  "avisos": ["e-mail não enviado"],
  "health": null,
  "rejeicoes": [{"linha": 4, "campo": "placa", "valor": "ZZZ", "motivo": "placa inválida"}]
}
```

São recusados com `400`: campo desconhecido ou faltando, tipo errado, `run_id` fora do padrão, horário fora do formato UTC, mais de 50 avisos ou de 1000 rejeições, e texto acima do limite (200 caracteres; `campo`, 64). Caracteres invisíveis viram escape (`\u202e`) antes de gravar.

Erros saem em JSON só com uma mensagem genérica (`400`, `401`, `403`, `404`, `405`, `409`, `413`, `415`, `429`, `500`, `503`), sem stack trace, caminho ou versão. Cada IP tem limite de 60 pedidos por minuto e de 10 respostas `401` por minuto; ao passar, a resposta é `429`. O banco e a pasta `data/` precisam ser do usuário, sem acesso de grupo e outros; o arquivo do banco é criado em `0600`.

### Envio pela CLI

Com `API_TOKEN` no `.env`, o `executar` manda o resumo de cada execução para `POST /v1/reports` em `API_URL` (vazio usa `http://127.0.0.1:5000`; fora do loopback, só `https`). Sem `API_TOKEN`, a CLI roda sem enviar. `API_URL` com outro esquema, usuário, caminho, query ou `http` fora do loopback é configuração inválida e a execução sai com `1`.

- Vão até 1000 rejeições (e menos, se o corpo passar de 1 MB); as contagens são sempre as reais.
- No loopback, cada conexão é conferida antes do primeiro byte do pedido: se o socket do servidor não for do usuário que roda a CLI, ou se o dono não puder ser lido em até 2 s, nada é enviado, nem o token. Assim, com a API parada, outro usuário da máquina que ouça na porta dela não recebe nada. Vale também para `https` no loopback: um proxy local precisa rodar com o mesmo usuário. Fora do loopback, quem identifica o servidor é o certificado.
- Cada tentativa tem prazo de 3 s para conectar e 10 s por leitura, e o envio inteiro, com todas as tentativas e esperas, tem prazo total de 30 s. Da resposta só são lidos o código e os cabeçalhos, até 64 KiB; passar do teto conta como falha de conexão. Só `5xx` e timeout repetem, até 3 tentativas com espera de 1 s e 2 s; `400`, `401`, `413`, `429`, redirecionamento e conexão recusada não repetem. Redirecionamento nunca é seguido e o certificado é sempre conferido.
- O cliente ignora proxy e `~/.netrc` do ambiente: o token vai só para a `API_URL`.
- API recusada, fora do ar ou de outro usuário vira o aviso `API: relatório não registrado` no log e no resumo local, sem mudar o código de saída. O resumo em `data/output/<run_id>/` guarda o lote mesmo sem a API.

## Painel

Painel do histórico, com envio de CSV, servido pela mesma API em `http://127.0.0.1:5000/painel/`. Fica ligado só com `PAINEL_SENHA` no `.env`; sem ela, `/painel/` responde `404` e a API segue normal. Gere a senha com:

```bash
python -c "import secrets; print(secrets.token_urlsafe(24))"
```

A senha precisa ter de 16 a 256 caracteres visíveis e ser diferente do `API_TOKEN`. Senha fraca impede a partida: menos de 10 caracteres diferentes; mais de um terço dos pares vizinhos iguais ou em sequência (`aaaa`, `abab`, `0123`); ou algum destes trechos, sem diferença de maiúsculas: `senha`, `password`, `passwd`, `admin`, `operador`, `painel`, `opsreport`, `ops-report`, `qwerty`, `12345`, `abcde`. Uma senha gerada pelo comando acima raramente é recusada (cerca de 1 em 200 mil); se for, gere outra.

Com o painel ligado, `PAINEL_SEGREDO` também é obrigatório: ele assina o formulário de [envio de CSV](#enviar-um-csv-pelo-painel), e sem ele a API não sobe. Gere com `python -c "import secrets; print(secrets.token_urlsafe(32))"`; precisa ter de 32 a 256 caracteres desse alfabeto, com pelo menos 16 diferentes, e não repetir o `API_TOKEN` nem a `PAINEL_SENHA`.

- Acesso por HTTP Basic com o usuário fixo `operador` e a senha do `.env`. Usuário e senha são comparados pelo SHA-256 com `hmac.compare_digest`, então o tempo de resposta não revela o tamanho da senha. Sem credencial ou com credencial errada, `401`; cada IP tem até 5 respostas `401` por minuto no painel antes do `429`.
- O link "Sair" (`/painel/sair`) responde `401` com o mesmo desafio, e o navegador descarta a senha guardada. Essa saída não conta no limite de `401` quando a senha estava certa.
- Três telas: o envio de CSV, descrito abaixo, a lista de execuções (20 por página, da mais recente para a mais antiga) e o detalhe de uma execução, com totais, avisos e rejeições (100 por página). Quando a execução tem 1000 rejeições gravadas, o detalhe mostra "Lista limitada a 1000 rejeições", porque a CLI envia no máximo esse número.
- No topo da lista, as métricas das últimas 30 execuções: percentual de linhas com problema e de execuções com falha técnica, cada um com a base (`n`) e a variação em pontos percentuais sobre as 30 anteriores. Ao lado, o início da última e o total do histórico.
- Abaixo, um gráfico em SVG do percentual de linhas com problema em cada uma das últimas 30 execuções, feito no servidor, sem JavaScript. Passar o mouse mostra o arquivo, a data e os números; uma marca embaixo da linha indica falha técnica.
- Filtro por status (`?status=`), com a contagem de cada um; valor fora dos quatro status conhecidos é ignorado e mostra todas. A paginação mantém o filtro e mostra "Página X de Y" e o total de itens.
- "Atualizado às hh:mm" é a hora em que a página foi montada, no fuso do sistema; "Recarregar" abre a mesma página e o mesmo filtro. Os outros horários são em UTC.
- O nome de cada execução é o do arquivo CSV. Na lista, um clique em qualquer ponto da linha abre o detalhe, mas o único link é o nome do arquivo, para teclado e leitor de tela; o `run_id` fica numa linha discreta do detalhe. O status é um selo com ícone e texto. Uma barra em SVG mostra a proporção de válidas, rejeitadas e falhas, com o texto embaixo. A lista usa a data curta (`18/12 21:46 UTC`); por extenso, só no detalhe.
- No detalhe, as rejeições aparecem agrupadas por campo e motivo, com a contagem e uma barra na escala do maior grupo (até 50 grupos; o excedente vira "Mais N grupos não mostrados"). Os grupos formam uma lista ao lado da tabela, que fica fixa e rola sozinha se não couber na tela (até 1200 px, vem acima da tabela), e o atual é marcado como "Selecionado". Cada grupo filtra a tabela por um código curto (`?grupo=`, os 8 primeiros dígitos do SHA-256 do par campo e motivo), e só vale código de grupo da própria execução; código desconhecido ou link antigo com `?campo=&motivo=` mostra todas. A paginação mantém o filtro.
- "Baixar PDF" (`/painel/execucoes/<run_id>/pdf`) monta na hora, a partir do banco, um PDF com o resumo e até 500 rejeições, sem fotos. Nenhum arquivo fica no servidor. Um PDF é gerado por vez (o pedido simultâneo recebe `503`), com limite de 10 por minuto por IP.
- O valor rejeitado só aparece quando o campo tem formato conhecido e o valor está nesse formato (`id`, `data`, `placa`, `nf`, `peso_kg`, `valor_frete` e `status`). Texto livre, como `motorista`, `origem` e `destino`, e valor fora do formato viram "(conteúdo oculto)"; o original está na linha indicada do CSV. A mesma regra vale no PDF e no servidor MCP.
- Nas telas de consulta, o banco é aberto só para leitura em três camadas: `mode=ro`, `PRAGMA query_only` e um autorizador que só libera `SELECT` nas duas tabelas do histórico.
- Só o envio de CSV grava: nas outras rotas, `POST`, `PUT`, `PATCH` e `DELETE` dão `405`. Os erros saem numa página HTML genérica, com link de volta à lista e sem stack trace, caminho ou versão.
- Todo texto vindo do CSV passa pelo autoescape do Jinja, tem os caracteres invisíveis trocados por escape (`\u202e`) e é cortado em 200 caracteres por campo.
- A CSP só permite CSS, fontes, imagens e scripts em arquivo do próprio servidor (`script-src 'self'`, só em `/painel`), sem estilo ou script inline, e a página não pode ser embutida em outro site. Na API, nenhum script é permitido. Os scripts são dois, em `ops_report/web/static/js/`, sem biblioteca: `tema.js`, do botão de tema, e `envio.js`, que desliga o botão do formulário depois do envio. O painel funciona sem JavaScript.
- Botão de tema no cabeçalho, com lua no tema claro e sol no escuro: cada clique troca o tema. A escolha fica no `localStorage` do navegador e vale em todas as páginas; sem escolha, ou com valor fora de `claro` e `escuro`, vale o tema do sistema. Sem JavaScript, o botão não aparece e vale o tema do sistema. As cores seguem os tokens de `ops_report/web/static/css/painel.css`, e `python -m scripts.contraste` confere o contraste de cada par nos três caminhos, claro, escuro e sistema (4,5:1 para texto, selos e filtros; 3:1 para foco, borda e barra).
- Funciona a partir de 360 px de largura, sem rolagem horizontal. Até 1024 px, cada execução da lista ocupa duas linhas, mais uma quando há falha técnica; até 640 px, cada rejeição vira um bloco.

### Enviar um CSV pelo painel

Em "Enviar CSV" (`http://127.0.0.1:5000/painel/enviar`), escolha um arquivo, como os da pasta `exemplos/`. Ele passa pelo mesmo validador da linha de comando, e a execução aparece no painel com o nome do arquivo. As fotos não são conferidas, e nenhum PDF ou e-mail é gerado.

| Limite | Valor |
|---|---|
| Arquivo | um por envio, até 1 MiB e 5.000 registros, em UTF-8 |
| Nome | até 60 letras sem acento, números, `-` e `_`, com final `.csv` |
| Frequência | 5 envios por minuto, um por vez |
| Histórico | recusa o envio a partir de 200 execuções gravadas, contando as da linha de comando |

- **Arquivo repetido** é recusado com `409` e um link para a execução original. A comparação é pelo SHA-256 do conteúdo, sem contar BOM, tipo de fim de linha e linhas vazias no fim. Só compara com outros envios do painel: a linha de comando não registra esse hash.
- **Arquivo inválido** (cabeçalho, tamanho, número de registros) é recusado com uma mensagem fixa, com a linha e a coluna esperada, sem repetir nada do arquivo. Linha inválida não recusa o arquivo: vira rejeição, como na linha de comando.
- **Teto de 200 execuções:** no histórico de demonstração, pare o servidor e rode `python -m ops_report.web.demo`, que recria o banco. O teto não vale para o envio da linha de comando pela API.
- **Outro site não envia por você.** O navegador reenvia a senha do painel sozinho, então o envio exige também um token assinado, que vale 30 minutos, e o cabeçalho `Origin` igual a `http://127.0.0.1:5000`. Quem abre por `localhost` é levado a esse endereço, e o navegador pode pedir a senha de novo.
- **Banco em uso** por outra gravação por mais de 1 segundo, ou outro envio em andamento, dá `503`: tente de novo.

### Histórico de demonstração

Para ver o painel cheio sem rodar a automação nem tocar no histórico de verdade (precisa de `API_TOKEN`, `PAINEL_SENHA` e `PAINEL_SEGREDO` no `.env`):

```bash
python -m ops_report.web.demo
python -m ops_report.web --banco data/demo.db
```

O primeiro comando recria `data/demo.db` com 72 execuções sintéticas, sempre iguais, e apaga o que havia nesse arquivo. Com `--hostil`, acrescenta uma execução com ataques simulados, para ver como o painel os esconde. `--banco` abre o servidor sobre outro arquivo de histórico; o padrão é `data/ops-report.db`.

### Alimentar o painel com um CSV de exemplo

A pasta `exemplos/` tem dois CSVs sintéticos: `entregas-semana.csv`, quase sem erros, e `entregas-com-problemas.csv`, com várias rejeições. O caminho mais curto é [enviar pelo painel](#enviar-um-csv-pelo-painel). Para passar pelo fluxo completo, com fotos, PDF e e-mail, com a API rodando em outro terminal:

```bash
python -m ops_report gerar                                          # cria data/input/ com o log e as fotos
cp exemplos/entregas-com-problemas.csv data/input/entregas.csv      # troca só o CSV
python -m ops_report executar
```

A execução aparece no painel com o nome `entregas.csv`. Os exemplos usam datas fixas de dezembro de 2026.

## Servidor MCP

Servidor MCP somente leitura sobre o mesmo histórico da API, com transporte stdio: o cliente MCP inicia o processo e conversa pelo stdin e stdout dele. Lê o SQLite direto, então não depende do token nem de a API estar no ar.

```bash
python -m ops_report.mcp_server            # banco em data/ops-report.db
python -m ops_report.mcp_server --banco caminho/outro.db
```

Sem o banco, sai com código 1 e uma linha no stderr. Serve a qualquer cliente MCP com transporte stdio: aponte-o para o Python do venv, com os caminhos absolutos da sua máquina. O formato abaixo é o mais comum; o nome e o lugar do arquivo mudam de cliente para cliente:

```json
{
  "mcpServers": {
    "ops-report": {
      "type": "stdio",
      "command": "/caminho/do/ops-report/.venv/bin/python",
      "args": ["-m", "ops_report.mcp_server"],
      "cwd": "/caminho/do/ops-report"
    }
  }
}
```

- Tools: `listar_execucoes(limite)`, da mais recente para a mais antiga; `detalhe_execucao(run_id)`, com as rejeições agrupadas por campo e motivo (até 50 grupos); e `listar_rejeicoes(run_id, campo, limite)`, por linha do CSV, com progresso pelo protocolo. `limite` vai de 1 a 50 (padrão 10); fora disso, a chamada é recusada.
- Resource `ops-report://ultima-execucao` (JSON da execução mais recente, ou `null`) e prompt `resumo_diario`, um roteiro para resumir a última execução com as tools.
- `run_id` precisa seguir o formato `AAAAMMDDTHHMMSSZ-xxxxxxxx` e `campo` precisa ser uma coluna do contrato do CSV ou `linha`. Erros saem com motivo fixo, sem stack trace, caminho nem o valor recebido.
- Somente leitura em três camadas: o banco é aberto com `mode=ro`, `PRAGMA query_only=ON` e o mesmo autorizador do painel, e nenhuma tool grava. Toda tool é anunciada com `readOnlyHint`.
- Todo retorno vem num envelope com um `aviso` de que o conteúdo de `dados` é dado não confiável, nunca instrução. Os textos têm os caracteres invisíveis trocados por escape (`\u202e`) e são cortados em 300 caracteres; listas e objetos param em 50 itens. O valor rejeitado segue a regra do painel: fora de um formato conhecido, vira "(conteúdo oculto)". A resposta inteira tem teto de 32 KiB: acima disso saem itens do fim da lista, com `"cortado": true` e `omitidos`, e, em último caso, o texto é cortado e termina em `…[cortado]`.
- `avisos` e `health` são lidos do banco com teto de 128 KiB e de 4 níveis, aqui, na API e no painel: o que estiver ilegível, com campo fora do contrato ou acima disso vira um aviso fixo na própria execução, sem derrubar a listagem.
- O servidor roda na sua máquina, mas quem recebe os dados é o modelo do cliente MCP: se ele estiver na nuvem, os dados consultados vão para lá.
- O stdout é só do protocolo; o log vai para o stderr, com os valores entre aspas (`%r`). Nenhum retorno inclui segredo ou caminho do `.env`.

## Verificações

```bash
python -m unittest discover -s tests -v
python -m scripts.contraste
ruff format --check .
bandit -r ops_report -ll
pip-audit -r requirements.txt --strict
pip-audit -r requirements-dev.txt --strict
ansible-lint ansible/
```

O CI (`.github/workflows/ci.yml`) roda em todo PR e em cada push na `main`, no Ubuntu 26.04 com Python 3.14:

| Job | O que confere |
|---|---|
| `testes` | `unittest` e formato (`ruff format --check`) |
| `seguranca` | Bandit e `pip-audit` sobre os dois `requirements` |
| `segredos` | Gitleaks (versão fixa 8.24.3) no histórico |
| `ansible` | `ansible-lint` |

O token do CI só lê o repositório, as ações são fixadas pelo SHA do commit e nenhum segredo do projeto é usado; `tests/test_ci.py` recusa um workflow que fuja disso. O Dependabot propõe atualizações toda semana.

Um falso positivo do Gitleaks só pode ser ignorado no `.gitleaksignore`, pela impressão digital (commit, arquivo, regra e linha), com um comentário de justificativa logo acima e apenas em `tests/`; um teste recusa qualquer outra forma.

O [docs/debugging.md](docs/debugging.md) registra uma investigação completa com `git bisect` e `pdb` e a leitura do profile com `cProfile`.

## Segurança

Para denunciar uma falha, veja o [SECURITY.md](SECURITY.md). O modelo de ameaças completo está no [AGENTS.md](AGENTS.md#modelo-de-ameaças); em resumo:

| Quem ou o quê | O que poderia tentar | Controle |
|---|---|---|
| Conteúdo do CSV, do log e das fotos | sair da pasta, injetar HTML ou SQL, esgotar memória, dar ordens a um agente de IA | validação por campo, tetos de tamanho, escape na saída, SQL parametrizado, retorno do MCP marcado como dado não confiável |
| Outro usuário da máquina | chamar a API, passar-se por ela para receber o token, ler arquivos, trocar uma pasta por link | conferência do dono da conexão nos dois lados, token, arquivos em `0600`, `data/` em `0700`, pastas abertas sem seguir link |
| Site aberto no navegador | alcançar a API local, enviar um CSV com a senha que o navegador guardou | conferência do `Host`, CORS desligado, token só no cabeçalho, `Origin` e token assinado no envio |
| Servidor SMTP | prender o envio, capturar a credencial | prazo total, teto de bytes e TLS com certificado verificado fora do loopback |
| Servidor no lugar da API | prender a execução, esgotar memória | prazo total, teto de bytes e redirecionamento nunca seguido |
| Dependência ou ação do CI adulterada | executar código | hash de cada pacote, ações por SHA, `pip-audit` e token do CI só de leitura |

Fora do escopo: quem já tem o mesmo usuário do programa, ou root, e quem tem acesso físico ao disco.

- **Dados sintéticos, sem criptografia em repouso.** Banco, PDFs e backups ficam protegidos só pelas permissões. Em uso real, criptografe o disco.
- **API só no loopback.** Ela fala HTTP sem TLS e só atende o próprio usuário da máquina. Para acesso de fora, seria preciso colocá-la atrás de um proxy com TLS e rever as conferências de `Host` e de dono da conexão; nunca mude só o endereço de escuta.

Riscos que continuam, conhecidos e aceitos:

- Os limites por minuto ficam na memória do processo e zeram quando a API reinicia.
- Muitas conexões lentas do próprio usuário podem ocupar as 20 conexões do servidor; cada uma cai depois de 30 s sem tráfego.
- O token do formulário de envio pode ser usado mais de uma vez dentro dos 30 minutos. Ele só serve junto com a senha e o `Origin` certos.
- O modelo de IA que usa o servidor MCP pode obedecer a um texto malicioso do histórico, mesmo com o aviso de dado não confiável.

### Rotação do token e da senha

1. Gere o valor novo: `python -c "import secrets; print(secrets.token_urlsafe(32))"` (`24` para `PAINEL_SENHA`).
2. Troque `API_TOKEN`, `PAINEL_SENHA` ou `PAINEL_SEGREDO` no `.env`.
3. Reinicie a API (`Ctrl+C` e `python -m ops_report.web`). O valor antigo deixa de valer na hora (com o `PAINEL_SEGREDO`, um formulário já aberto precisa ser recarregado), e a CLI lê o novo na execução seguinte.

## Resposta a incidentes

Seis passos para três cenários.

### Token da API vazado

1. **Preparação:** o token fica só no `.env` em `0600` e nunca vai para o log (`test_token_nunca_vai_para_o_log`).
2. **Detecção:** procure `autenticação recusada` ou `relatório gravado` fora de hora no log da API, que sai no terminal onde ela roda.
3. **Análise:** compare as execuções do painel com as de `data/output/`: `ls data/output`. Um `run_id` sem pasta, com menos de 30 dias, não veio da CLI desta máquina.
4. **Contenção:** pare a API com `Ctrl+C`.
5. **Erradicação:** gere outro token e troque no `.env` ([rotação](#rotação-do-token-e-da-senha)); token fraco impede a partida (`test_token_com_poucos_caracteres_distintos_e_recusado`).
6. **Recuperação:** suba a API com `python -m ops_report.web`, confira que o token antigo dá `401` (`test_sem_token_ou_com_token_invalido_da_401`) e, se houver registro falso, [restaure o backup](#backup-do-banco).

### Segredo enviado ao Git

1. **Preparação:** o `.env` está no `.gitignore` e o job `segredos` roda o Gitleaks em todo PR.
2. **Detecção:** o job falha, ou localmente: `docker run --rm -v "$PWD:/repo:ro" ghcr.io/gitleaks/gitleaks:v8.24.3 git /repo --redact`.
3. **Análise:** ache os commits e as branches com `git log --all --oneline -- <arquivo>`.
4. **Contenção:** revogue o segredo primeiro ([rotação](#rotação-do-token-e-da-senha)). Depois do push, considere-o lido, mesmo que o commit seja apagado.
5. **Erradicação:** só então limpe o histórico com `git filter-repo --invert-paths --path <arquivo>`. Na `main`, o force push é bloqueado pela regra da branch e exige suspendê-la pelo tempo da limpeza.
6. **Recuperação:** rode o Gitleaks de novo. Ignorar o achado em código ou configuração não é aceito (`TesteGitleaksIgnore`).

### Entrada maliciosa nos dados

1. **Preparação:** teste as defesas com `python -m ops_report gerar --hostil` e depois `python -m ops_report executar`.
2. **Detecção:** a linha vira rejeição, a execução termina com código `2` e o log mostra o valor escapado: `grep rejeitada data/logs/ops-report.log`.
3. **Análise:** veja linha, campo e motivo no PDF, no painel ou na tool `listar_rejeicoes`.
4. **Contenção:** nenhuma ação na execução; a linha não entra nos totais nem nas fotos (`test_payloads_maliciosos_viram_rejeicao_por_formato`).
5. **Erradicação:** corrija ou bloqueie a origem do arquivo. Se o payload é de um tipo novo, acrescente um teste com ele antes de mexer na validação.
6. **Recuperação:** rode `python -m ops_report executar` com o arquivo corrigido e confira que nada foi interpretado na saída (`test_markup_de_imagem_e_link_nao_le_arquivo_nem_busca_url`, `test_xss_gravado_direto_sai_escapado`).

## Mapa dos cursos

| Curso | Onde aparece |
|---|---|
| 1. Crash Course on Python | `dataclass`, funções, coleções e módulos em `ops_report/` |
| 2. Using Python to Interact with the Operating System | CSV, regex, logs, `argparse`, permissões Unix, Bash (`scripts/run_daily.sh`) e `unittest` |
| 3. Introduction to Git and GitHub | uma branch por mudança, PRs, tags e `git bisect` |
| 4. Troubleshooting and Debugging Techniques | logging, falhas parciais, `pdb` e `cProfile` ([docs/debugging.md](docs/debugging.md)) |
| 5. Configuration Management and the Cloud | Ansible, cron e CI com GitHub Actions |
| 6. Automating Real-World Tasks with Python | Pillow, ReportLab, e-mail, `psutil`, `requests` e API Flask |
| Introduction to MCP | servidor em Python com tools, resource e prompt |
| MCP: Advanced Topics | transporte stdio, log e notificações de progresso |

Os seis primeiros são do Google IT Automation with Python Professional Certificate; os dois últimos, da Anthropic.

## Licença

[MIT](LICENSE). As fontes do painel seguem a SIL Open Font License 1.1.
