# Debugging e profiling

Registro de uma investigação completa: um bug sutil plantado numa branch de treino, achado com `git bisect`, explicado com `pdb` e corrigido com teste de regressão. No fim, a leitura do profile do `executar` com `cProfile` e `pstats`.

A branch de treino (`treino/bisect`) é descartável e não vai para a `main`. Da investigação, só o teste de regressão e este documento chegam à `main`: o código da `main` nunca teve o bug, então ali não há correção a levar, só o teste que impede a volta dele.

## 1. Sintoma

A regra de negócio diz que uma entrega com data futura é rejeitada com o motivo `data futura`, e o projeto usa UTC em todo horário. Na branch de treino, numa máquina em UTC+14 (e na VM em `America/Sao_Paulo`, entre 21h e meia-noite), uma entrega datada de amanhã em UTC passava como válida.

Reprodução mínima, com um CSV de uma linha datada de amanhã (UTC):

```
TZ=Etc/GMT-14 python investigar.py entregas.csv
válidas: 1 rejeições: 0        # esperado: válidas: 0 rejeições: 1
```

O detalhe que torna o bug sutil: os 770 testes passavam com ele. Todos os testes da regra de data passam um `hoje` explícito para a validação, e nenhum exercitava o valor padrão, calculado dentro de `validar_csv`.

## 2. Teste que detecta o bug

`TesteDataDeReferenciaEmUtc`, em `tests/test_validation_csv.py`, chama `validar_csv` sem `hoje` e troca o fuso do processo (`TZ` e `time.tzset()`) para `Etc/GMT+12` e `Etc/GMT-14`. Esses dois fusos ficam a 26 horas de distância, então, a qualquer hora do dia, a data local de pelo menos um deles difere da data UTC. Em cada fuso, o CSV tem uma linha datada de hoje (UTC), que precisa ser aceita, e uma de amanhã (UTC), que precisa ser rejeitada com `data futura`.

O teste não depende de como o código calcula a data: ele observa só o comportamento. Se a data UTC virar durante a execução (perto da meia-noite UTC), o teste é pulado em vez de dar um falso vermelho.

Com o bug, o teste falha no fuso UTC+14:

```
FAIL: ... (fuso='Etc/GMT-14')
AssertionError: Lists differ: [1, 2] != [1]
```

## 3. `git bisect`

A branch de treino tem 8 commits sobre a `main`. Todas as mensagens falam só de docstrings, e um dos commits esconde a troca do bug. Com o teste salvo como arquivo não versionado (o checkout do bisect não mexe em arquivo não versionado), o bisect roda sozinho:

```
git bisect start treino/bisect main    # ruim, bom
git bisect run .venv/bin/python -m unittest tests.test_regressao_data_utc
git bisect log > bisect.log
git bisect reset
```

O `git bisect run` usa o código de saída do comando: 0 marca o commit como bom, de 1 a 127 (exceto 125) como ruim e 125 manda pular. O `unittest` sai com 1 quando um teste falha, então serve direto.

Log da busca, 3 passos para 8 commits (log₂ 8):

```
# bad:  [c2524ec] Validação: docstring das linhas rejeitadas
# good: [e114d7c] Merge pull request #18 from Israelisl/feature/s10-painel
# bad:  [c618d72] Validação: docstrings da leitura do lote
# good: [b3a1b24] Validação: docstring da falha técnica
# good: [c43eacd] Validação: docstring do resultado
# first bad commit: [c618d72] Validação: docstrings da leitura do lote
```

Os hashes existem só na branch local de treino.

O `git show c618d72` mostra o que a mensagem esconde: além de uma docstring, o commit extraiu a data de referência para uma função nova.

```diff
-from datetime import UTC, date, datetime
+from datetime import date
+def _hoje() -> date:
+    """Data de referência da regra de data futura."""
+    return date.today()
-    hoje = hoje or datetime.now(UTC).date()
+    hoje = hoje or _hoje()
```

## 4. Causa, com `pdb`

Um script de apoio (`investigar.py`, fora do repositório) grava o CSV de uma linha datada de amanhã (UTC), chama `breakpoint()` e depois `validar_csv`. Sessão com `TZ=Etc/GMT-14`:

```
-> breakpoint()
(Pdb) p amanha
'2026-12-19'
(Pdb) s                                       # vai para a linha da chamada
-> resultado = validar_csv(caminho)
(Pdb) b ops_report/validation.py:336         # linha "hoje = hoje or _hoje()"
(Pdb) c
-> hoje = hoje or _hoje()
(Pdb) p hoje
None                                          # a CLI não passa hoje: vale o padrão
(Pdb) s                                       # entra em _hoje
--Call--
-> def _hoje() -> date:
(Pdb) n
-> return date.today()
(Pdb) p date.today()
datetime.date(2026, 12, 19)                   # data local, UTC+14
(Pdb) p __import__('datetime').datetime.now(__import__('datetime').UTC).date()
datetime.date(2026, 12, 18)                   # data UTC
(Pdb) n
--Return--
-> return date.today()  ->datetime.date(2026, 12, 19)
(Pdb) n
(Pdb) p hoje
datetime.date(2026, 12, 19)
(Pdb) c
válidas: 1 rejeições: 0
```

Causa: `date.today()` devolve a data no fuso local da máquina, não em UTC. Com `hoje` um dia adiantado, a comparação `entrega.data <= hoje` aceita a entrega de amanhã. Num fuso atrás de UTC, como `America/Sao_Paulo`, o erro aparece ao contrário: depois das 21h, `hoje` fica um dia atrasado, e uma entrega de hoje (UTC) é rejeitada como `data futura`.

Comandos usados: `breakpoint()` abre o `pdb` na linha; `s` entra na função chamada; `n` executa a linha sem entrar; `p` imprime uma expressão; `b arquivo:linha` cria um ponto de parada; `c` continua até o próximo ponto de parada ou até o fim.

Ao sair, o Python 3.14 imprime vários `Exception ignored while calling weakref callback ... bdb.py` porque o processo encerra com o ponto de parada ainda ativo. É ruído do encerramento do `bdb`, não erro do programa: um `cl` (limpar pontos de parada) antes do último `c` evita esse ruído.

## 5. Correção

Na branch de treino, o commit `Validação: data de referência em UTC` faz `_hoje()` voltar a `datetime.now(UTC).date()`, e o teste passa de vermelho para verde. Na `main`, o código sempre usou `datetime.now(UTC).date()`. O que entra é o teste de regressão, que fecha a lacuna: antes dele, nenhum teste provava que o valor padrão de `hoje` é a data UTC.

## 6. Profile do `executar`

Medição com os dados sintéticos padrão (206 linhas, 21 imagens), um `.env` só com os valores de `.env.example`, sem Mailpit no ar (porta 1025 fechada) e sem `API_TOKEN`, ou seja, sem envio à API:

```
python -m cProfile -o executar.prof -m ops_report executar --env profile.env
```

Leitura com `pstats`:

```python
import pstats

p = pstats.Stats("executar.prof").strip_dirs()
p.sort_stats("cumulative").print_stats(25)  # tempo da função mais o das que ela chama
p.sort_stats("tottime").print_stats(15)  # tempo só dentro da própria função
```

Total: 829.637 chamadas em 5,35 s de relógio, das quais só cerca de 1,3 s é CPU (`time`: `real 5,5s`, `user 1,26s`).

| Etapa | Acumulado | O que é |
|---|---|---|
| `time.sleep` (3 chamadas) | 4,07 s | esperas de projeto, não trabalho |
| ├ `mailer.enviar` | 3,03 s | backoff de 1 s + 2 s entre as 3 tentativas (SMTP recusou a conexão) |
| └ `health.medir` → `psutil.cpu_percent` | 1,04 s | janela de 1 s para medir o uso de CPU |
| importação dos módulos | ≈ 0,53 s | Pillow, ReportLab, psutil e a própria CLI |
| `images.processar_imagens` | 0,40 s | decodificar, reduzir e regravar 21 fotos |
| `report_pdf.gerar_pdf` | 0,28 s | montar o PDF e codificar as miniaturas |
| `validation.validar_csv` | 0,05 s | validar as 206 linhas (dois passes) |

Em `tottime`, depois do `sleep`, as funções que mais gastam tempo próprio são as rotinas em C do Pillow (`encode_to_file` 0,09 s, `copy` 0,07 s, `resize` 0,05 s, `decode` 0,05 s) e a codificação ASCII85 do ReportLab (`_py_asciiBase85Encode` 0,08 s, ou 0,13 s acumulado).

Leitura:

- Três quartos do tempo de relógio são espera deliberada. Com o SMTP no ar, o backoff não acontece e a execução cai para cerca de 2,3 s. A janela do `cpu_percent` é o preço de uma medida real de CPU: sem intervalo, o psutil compara com a chamada anterior, e a primeira chamada devolve um valor sem sentido.
- No trabalho de CPU, imagens e PDF somam quase 0,7 s e a validação é desprezível. A importação pesa tanto quanto as imagens, mas é custo fixo de uma execução diária.
- `_py_asciiBase85Encode` é a versão em Python puro do ReportLab, usada quando a extensão em C `_rl_accel` não está instalada. É o único ponto com um ganho fácil, mas 0,13 s numa execução diária não justifica dependência nova.
- Conclusão: nada a otimizar agora. O tempo é dominado por espera de rede e de medição, ambas intencionais e já com teto (3 tentativas, 1 s de janela).
