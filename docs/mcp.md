# Servidor MCP

[Voltar ao README](../README.md)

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
