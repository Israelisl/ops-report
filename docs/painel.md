# Painel

[Voltar ao README](../README.md)

Painel do histórico, com envio de CSV, servido pela mesma API em `http://127.0.0.1:5000/painel/`. Fica ligado só com `PAINEL_SENHA` no `.env`; sem ela, `/painel/` responde `404` e a API segue normal. Gere a senha com:

```bash
python -c "import secrets; print(secrets.token_urlsafe(24))"
```

A senha precisa ter de 16 a 256 caracteres visíveis e ser diferente do `API_TOKEN`. Senha fraca impede a partida: menos de 10 caracteres diferentes; mais de um terço dos pares vizinhos iguais ou em sequência (`aaaa`, `abab`, `0123`); ou algum destes trechos, sem diferença de maiúsculas: `senha`, `password`, `passwd`, `admin`, `operador`, `painel`, `opsreport`, `ops-report`, `qwerty`, `12345`, `abcde`. Uma senha gerada pelo comando acima raramente é recusada (cerca de 1 em 200 mil); se for, gere outra.

Com o painel ligado, `PAINEL_SEGREDO` também é obrigatório: ele assina o formulário de [envio de CSV](#enviar-um-csv-pelo-painel), e sem ele a API não sobe. Gere com `python -c "import secrets; print(secrets.token_urlsafe(32))"`; precisa ter de 32 a 256 caracteres desse alfabeto, com pelo menos 16 diferentes, e não repetir o `API_TOKEN` nem a `PAINEL_SENHA`.

- Acesso por HTTP Basic com o usuário fixo `operador` e a senha do `.env`. Usuário e senha são comparados pelo SHA-256 com `hmac.compare_digest`, então o tempo de resposta não revela o tamanho da senha. Sem credencial ou com credencial errada, `401`; cada IP tem até 5 respostas `401` por minuto no painel antes do `429`.
- O link "Sair" (`/painel/sair`) responde `401` com o mesmo desafio, e o navegador descarta a senha guardada. Essa saída não conta no limite de `401` quando a senha estava certa.
- Três telas: o envio de CSV, descrito abaixo, a lista de execuções (20 por página, da mais recente para a mais antiga) e o detalhe de uma execução, com totais, avisos e rejeições (100 por página). Quando a execução tem 1000 rejeições gravadas, o detalhe mostra "Lista limitada a 1000 rejeições", porque a CLI envia no máximo esse número.
- No topo da lista, as métricas das últimas 30 execuções: percentual de linhas com problema, com a variação em pontos percentuais sobre as 30 anteriores; percentual de execuções com falha técnica, com a contagem (`1 de 30`); e o total de entregas lidas. Sob o título, o início da última execução e o total do histórico.
- Abaixo, um gráfico em SVG do percentual de linhas com problema em cada uma das últimas 30 execuções, feito no servidor, sem JavaScript. Passar o mouse mostra o arquivo, a data e os números; uma marca embaixo da linha indica falha técnica. A linha tracejada é a média do período (total de linhas com problema sobre o total de entregas, o mesmo número da métrica), e as barras acima dela têm outra cor.
- Ao lado do gráfico (até 1024 px, abaixo dele), "Por que as linhas foram rejeitadas" mostra os seis pares de campo e motivo mais comuns nas mesmas 30 execuções, com a contagem e uma barra na escala do maior.
- Filtro por status (`?status=`), com a contagem de cada um; valor fora dos quatro status conhecidos é ignorado e mostra todas. A paginação mantém o filtro e mostra "Página X de Y" e o total de itens.
- "Atualizado às hh:mm" é a hora em que a página foi montada, no fuso do sistema; "Recarregar" abre a mesma página e o mesmo filtro. Os outros horários são em UTC.
- O nome de cada execução é o do arquivo CSV. Na lista, um clique em qualquer ponto da linha abre o detalhe, mas o link para ele é só o nome do arquivo, para teclado e leitor de tela; cada linha tem também o próprio "Baixar PDF"; o `run_id` fica numa linha discreta do detalhe. No detalhe, o status é um selo com ícone e texto; na lista, só a falha técnica usa selo, e os outros status são um ponto colorido com texto. Uma barra em SVG mostra a proporção de válidas, rejeitadas e falhas, com o texto embaixo. A lista usa a data curta (`18/12 21:46 UTC`); por extenso, só no detalhe.
- No detalhe, as rejeições aparecem agrupadas por campo e motivo, com a contagem e uma barra na escala do maior grupo (até 50 grupos; o excedente vira "Mais N grupos não mostrados"). Os grupos formam uma lista ao lado da tabela, que fica fixa e rola sozinha se não couber na tela (até 1200 px, vem acima da tabela), e o atual é marcado como "Selecionado". Cada grupo filtra a tabela por um código curto (`?grupo=`, os 8 primeiros dígitos do SHA-256 do par campo e motivo), e só vale código de grupo da própria execução; código desconhecido ou link antigo com `?campo=&motivo=` mostra todas. A paginação mantém o filtro.
- "Baixar PDF" (`/painel/execucoes/<run_id>/pdf`) monta na hora, a partir do banco, um PDF com o resumo e até 500 rejeições, sem fotos. Nenhum arquivo fica no servidor. Um PDF é gerado por vez (o pedido simultâneo recebe `503`), com limite de 10 por minuto por IP.
- O valor rejeitado só aparece quando o campo tem formato conhecido e o valor está nesse formato (`id`, `data`, `placa`, `nf`, `peso_kg`, `valor_frete` e `status`). Texto livre, como `motorista`, `origem` e `destino`, e valor fora do formato viram "(conteúdo oculto)"; o original está na linha indicada do CSV. A mesma regra vale no PDF e no servidor MCP.
- Nas telas de consulta, o banco é aberto só para leitura em três camadas: `mode=ro`, `PRAGMA query_only` e um autorizador que só libera `SELECT` nas duas tabelas do histórico.
- Só o envio de CSV grava: nas outras rotas, `POST`, `PUT`, `PATCH` e `DELETE` dão `405`. Os erros saem numa página HTML genérica, com link de volta à lista e sem stack trace, caminho ou versão.
- Todo texto vindo do CSV passa pelo autoescape do Jinja, tem os caracteres invisíveis trocados por escape (`\u202e`) e é cortado em 200 caracteres por campo.
- A CSP só permite CSS, fontes, imagens e scripts em arquivo do próprio servidor (`script-src 'self'`, só em `/painel`), sem estilo ou script inline, e a página não pode ser embutida em outro site. Na API, nenhum script é permitido. Os scripts são dois, em `ops_report/web/static/js/`, sem biblioteca: `tema.js`, do botão de tema, e `envio.js`, que desliga o botão do formulário depois do envio. O painel funciona sem JavaScript.
- Botão de tema no cabeçalho, com lua no tema claro e sol no escuro: cada clique troca o tema. A escolha fica no `localStorage` do navegador e vale em todas as páginas; sem escolha, ou com valor fora de `claro` e `escuro`, vale o tema do sistema. Sem JavaScript, o botão não aparece e vale o tema do sistema. As cores seguem os tokens de `ops_report/web/static/css/painel.css`, e `python -m scripts.contraste` confere o contraste de cada par nos três caminhos, claro, escuro e sistema (4,5:1 para texto, selos e filtros; 3:1 para foco, borda e barra).
- Funciona a partir de 360 px de largura, sem rolagem horizontal. Até 1088 px, cada execução da lista ocupa duas linhas, mais uma quando há falha técnica, com o "Baixar PDF" embaixo e a barra na base; até 640 px, cada rejeição vira um bloco.

## Enviar um CSV pelo painel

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

## Histórico de demonstração

Para ver o painel cheio sem rodar a automação nem tocar no histórico de verdade (precisa de `API_TOKEN`, `PAINEL_SENHA` e `PAINEL_SEGREDO` no `.env`):

```bash
python -m ops_report.web.demo
python -m ops_report.web --banco data/demo.db
```

O primeiro comando recria `data/demo.db` com 72 execuções sintéticas, sempre iguais, e apaga o que havia nesse arquivo. Com `--hostil`, acrescenta uma execução com ataques simulados, para ver como o painel os esconde. `--banco` abre o servidor sobre outro arquivo de histórico; o padrão é `data/ops-report.db`.

## Alimentar o painel com um CSV de exemplo

A pasta `exemplos/` tem dois CSVs sintéticos: `entregas-semana.csv`, quase sem erros, e `entregas-com-problemas.csv`, com várias rejeições. O caminho mais curto é [enviar pelo painel](#enviar-um-csv-pelo-painel). Para passar pelo fluxo completo, com fotos, PDF e e-mail, com a API rodando em outro terminal:

```bash
python -m ops_report gerar                                          # cria data/input/ com o log e as fotos
cp exemplos/entregas-com-problemas.csv data/input/entregas.csv      # troca só o CSV
python -m ops_report executar
```

A execução aparece no painel com o nome `entregas.csv`. Os exemplos usam datas fixas de dezembro de 2026.

## Fontes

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
