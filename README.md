# ops-report

Aplicação prática de automação Python, administração de sistemas e servidor MCP.

O objetivo é uma ferramenta de linha de comando, executada todo dia, que valida dados sintéticos de entregas, gera um relatório em PDF, envia por e-mail, checa a saúde da máquina e registra cada execução numa API própria. É um projeto de estudo pessoal que aplica o conteúdo do Google IT Automation with Python Professional Certificate e dos cursos de MCP da Anthropic, sem vínculo com essas empresas nem aprovação delas.

Todos os dados do projeto (entregas, motoristas, placas, notas fiscais, fotos, logs e endereços de e-mail) são sintéticos e fictícios, criados pelo gerador ou escritos à mão para os testes. Os nomes de cidades são municípios reais, usados só como rótulo. Qualquer semelhança com pessoas, veículos ou empresas reais é coincidência.

**Status:** em desenvolvimento. Por enquanto existem o contrato de dados, o gerador de dados sintéticos, a validação do CSV, a análise do log, o processamento das fotos, o relatório em PDF e o envio por e-mail.

## Requisitos

- Linux (desenvolvido no Ubuntu 26.04)
- Python 3.14 com `venv`
- Git
- Docker com Compose, só para testar o e-mail com o Mailpit

## Instalação

```bash
git clone git@github.com:Israelisl/ops-report.git
cd ops-report
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env
chmod 600 .env
```

## Dados de entrada

Todos os dados são sintéticos. Para gerá-los em `data/input/`:

```bash
python -m ops_report.generator
```

| Opção | Padrão | Efeito |
|---|---|---|
| `--seed N` | `42` | A mesma seed gera sempre os mesmos arquivos |
| `--proporcao-erros P` | `0.1` | Fração das entregas com um erro proposital (de `0` até menos de `1`) |
| `--maliciosos` | desligado | Acrescenta 5 entregas com entradas hostis, usadas para testar as defesas |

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

Uma falha vira aviso no log e o comando termina com código 1, sem levantar exceção; configuração inválida termina com código 2.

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

O comando termina com código 0 quando tudo está ok, 1 em alerta e 2 com configuração inválida.

## Verificações

```bash
python -m unittest discover -s tests -v
bandit -r ops_report -ll
pip-audit -r requirements.txt
ruff format --check .
```
