# Etapa 5 — `/meta`

Plano de implementação da etapa 5, em tasks pequenas e sequenciais. Escrito para o `kally-python` (implementa uma task por vez), o `kally-revisor` (revisa) e o usuário (acompanha e testa).

**Status:** 🔧 em andamento (T1 feita em 14/12/2026) · **Etapa anterior:** 4 (concluída) · **Fontes:** RN-018 em [regras-de-negocio.md](../regras-de-negocio.md), D-051 em [decisoes.md](../decisoes.md) e a seção 8 de [exemplos.md](../exemplos.md). Em caso de dúvida, valem esses documentos.

---

## 1. Objetivo

Ao fim da etapa:
- `/meta 2000` define a meta, `/meta` consulta e `/meta off` (ou `/meta 0`) remove;
- o `/r` e o botão "🔄 Tentar novamente" mostram o saldo junto do total de hoje, para quem tem meta;
- para quem não tem meta, nenhuma resposta muda.

**Fora da etapa:** o `/dia` (etapa 6, que já nasce com o saldo), o saldo nas respostas de corrigir e apagar (etapa 7) e o histórico de metas (D-051).

## 2. Como trabalhar com este plano

- Uma task por vez, na ordem. Cada uma termina com os testes passando no Docker local (`docker compose run --rm bot pytest`) e um resumo curto ao usuário.
- Regras de sempre: nunca ler o `.env`, textos iguais aos do `exemplos.md`, testes sem Gemini nem Telegram reais.
- Se algo no código contradisser o plano, **pare e pergunte**.

| # | Task | Arquivos principais | Depende de |
|---|---|---|---|
| T1 | Docs e decisões ✅ | `Docs/`, `README.md` | — |
| T2 | Migração e consultas | `migrations/002_meta.sql`, `app/db.py`, testes de banco | T1 |
| T3 | Comando `/meta` | `app/handlers.py`, `app/main.py`, `tests/test_meta.py` | T2 |
| T4 | Saldo no `/r` e no botão | `app/db.py`, `app/handlers.py`, `tests/conftest.py`, testes | T3 |
| T5 | Revisão e fechamento | docs | T4 |

---

## T2 — Migração e consultas

**Fazer:**
1. `migrations/002_meta.sql`, sem tocar na `001`:
   ```sql
   -- Meta diária de calorias definida com /meta (RN-018, D-051). NULL = sem meta.
   ALTER TABLE usuarios
       ADD COLUMN meta_kcal integer CHECK (meta_kcal BETWEEN 500 AND 10000);
   ```
   O `CHECK` aceita `NULL`.
2. `app/db.py`:
   - `definir_meta(pool, telegram_id, meta_kcal: int | None) -> None`: `UPDATE` em `usuarios`; `None` remove. Quem chama já salvou o usuário.
   - `consultar_meta(pool, telegram_id) -> int | None`.
   - `total_do_dia(pool, telegram_id, data) -> int`: a mesma soma do fim de `registrar_refeicao`. O SQL fica numa constante, usada nos dois lugares.

**Testes (Postgres real):**
- usuário novo não tem meta; definir, trocar e remover;
- o `CHECK` recusa 499 e 10001 e aceita 500, 10000 e `NULL`;
- `salvar_usuario` com outro nome **não apaga** a meta;
- a migração 002 preserva usuários que já existiam, sem meta;
- a meta e o total de João não se misturam com os de Maria; dia sem refeição soma 0.

**Pronto quando:** os testes passam e nenhuma resposta do bot mudou.

---

## T3 — Comando `/meta`

**Fazer:**
1. Funções puras em `app/handlers.py`:
   - leitura do argumento, separando quatro casos: número, remover (`off` ou `0`), fora da faixa e não entendi. Regex com `re.ASCII`, como no `/peso`. O ponto só vale como milhar, seguido de exatamente 3 dígitos;
   - `formatar_saldo(meta, total)`: `faltam 580 kcal`, `meta atingida` ou `passou 230 kcal`;
   - a resposta do `/meta`, com `hoje` por parâmetro. Saldo só quando `data == hoje`.
2. `comando_meta`, no molde do `comando_peso`: chama `db.salvar_usuario` antes de tudo, tira a data de `message.date` (RN-007) e usa o relógio só para decidir entre `total hoje` e `total de 31/10`.
3. `app/main.py`: `CommandHandler("meta", ..., filters=filters.UpdateType.MESSAGE)`.

Banco fora do ar e erro inesperado já são tratados pelo `tratar_erro`, com os textos atuais.

**Testes:**
- aceitos: `2000`, `2.000`, `10.000`, `2000 kcal`, `2000kcal`, `500`, `10000`, `0`, `off`, `OFF`;
- fora da faixa: `1`, `499`, `10001` e um número gigante;
- não entendi: `2000,5`, `1500.5`, `2.0`, `-500`, `abc`, `2000 1500`;
- saldo: falta, exato, passou e milhar;
- handler: definir, trocar, consultar com e sem meta, remover com e sem meta; valor recusado não altera a meta;
- `/meta` como primeiro comando da pessoa (a linha em `usuarios` precisa existir);
- enviado às 23:59 e processado depois da meia-noite: total do dia do envio, sem saldo;
- chat não autorizado é ignorado; mensagem editada também; banco fora do ar e erro inesperado.

---

## T4 — Saldo no `/r` e no botão

**Fazer:**
1. `db.registrar_refeicao` lê a meta na **mesma transação** do total e devolve os dois. Uma consulta separada, depois de gravar, criaria mais um ponto de falha com a refeição já registrada.
2. `resposta_refeicao` ganha `meta: int | None = None` e acrescenta ` · {saldo}` ao fim da primeira linha, só com meta e `data == hoje`.
3. `processar_refeicao` repassa a meta. O `/r` e o botão usam essa função, então os dois ganham o saldo.
4. Atualizar o `banco_falso_r` do `conftest.py` e os testes que conferem o retorno de `registrar_refeicao`.
5. O comentário de `handlers.py` que cita "/exportar (etapa 8)" passa a citar só o `/exportar`, sem número.

**Testes:**
- sem meta, as respostas do `/r` ficam idênticas às atuais (os textos esperados nos testes existentes não mudam);
- com meta: falta, exato e passou; com `Ignorei: ...`, o saldo fica na primeira linha;
- `/r` de ontem processado hoje: sem saldo;
- botão no mesmo dia: com saldo; no dia seguinte: sem saldo;
- de ponta a ponta no Postgres real: `/meta`, `/r`, `/meta off`, `/r`.

---

## T5 — Revisão e fechamento

1. Revisão da etapa pelo `kally-revisor` e correção das ressalvas.
2. Testes completos no Docker local.
3. Teste do usuário no Telegram (seção 3).
4. Na aprovação: etapa 5 com ✅, "O que funciona hoje" no `andamento.md`, status e roadmap do `README.md`.

---

## 3. Como o usuário testa no Telegram

Reinicie o bot antes (`docker compose restart bot`), para a migração 002 ser aplicada. Se quiser o comando no menu do Telegram, inclua `meta` no `/setcommands` do BotFather.

1. `/meta` → avisa que não há meta definida.
2. `/r 1 banana` → resposta igual à de antes, sem saldo.
3. `/meta 2000` → mostra a meta, o total de hoje e quanto falta.
4. `/r 1 banana` → o saldo aparece no fim da primeira linha e bate com a conta.
5. `/meta 500`, com mais de 500 kcal no dia → `passou X kcal`.
6. `/meta 2.000` e `/meta 2000 kcal` → a mesma resposta do passo 3, com o total atual.
7. `/meta 200` e `/meta abc` → as mensagens de erro; `/meta` mostra que a meta não mudou.
8. A outra pessoa manda `/r` → sem saldo, se ela não definiu meta.
9. `/meta off` → "meta removida"; o próximo `/r` volta a sair sem saldo.
