# API do histórico

[Voltar ao README](../README.md)

API Flask que recebe e guarda o resumo de cada execução no SQLite (`data/ops-report.db`). É servida pelo `waitress` só em `127.0.0.1:5000`, com `debug` desligado:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"   # gera o token
python -m ops_report.web
```

O token vai em `API_TOKEN` no `.env`: de 32 a 256 caracteres do alfabeto de `secrets.token_urlsafe` (letras, dígitos, `-` e `_`), com pelo menos 16 caracteres diferentes. Ausente ou fraco, a API não sobe: um valor como `aaaa…` ou o token fixo dos testes é recusado. Para trocar, veja [Rotação do token e da senha](../README.md#rotação-do-token-e-da-senha).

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

## Envio pela CLI

Com `API_TOKEN` no `.env`, o `executar` manda o resumo de cada execução para `POST /v1/reports` em `API_URL` (vazio usa `http://127.0.0.1:5000`; fora do loopback, só `https`). Sem `API_TOKEN`, a CLI roda sem enviar. `API_URL` com outro esquema, usuário, caminho, query ou `http` fora do loopback é configuração inválida e a execução sai com `1`.

- Vão até 1000 rejeições (e menos, se o corpo passar de 1 MB); as contagens são sempre as reais.
- No loopback, cada conexão é conferida antes do primeiro byte do pedido: se o socket do servidor não for do usuário que roda a CLI, ou se o dono não puder ser lido em até 2 s, nada é enviado, nem o token. Assim, com a API parada, outro usuário da máquina que ouça na porta dela não recebe nada. Vale também para `https` no loopback: um proxy local precisa rodar com o mesmo usuário. Fora do loopback, quem identifica o servidor é o certificado.
- Cada tentativa tem prazo de 3 s para conectar e 10 s por leitura, e o envio inteiro, com todas as tentativas e esperas, tem prazo total de 30 s. Da resposta só são lidos o código e os cabeçalhos, até 64 KiB; passar do teto conta como falha de conexão. Só `5xx` e timeout repetem, até 3 tentativas com espera de 1 s e 2 s; `400`, `401`, `413`, `429`, redirecionamento e conexão recusada não repetem. Redirecionamento nunca é seguido e o certificado é sempre conferido.
- O cliente ignora proxy e `~/.netrc` do ambiente: o token vai só para a `API_URL`.
- API recusada, fora do ar ou de outro usuário vira o aviso `API: relatório não registrado` no log e no resumo local, sem mudar o código de saída. O resumo em `data/output/<run_id>/` guarda o lote mesmo sem a API.
