# Etapa 4 · T6 — Clique no botão "Tentar novamente"

Documento de implementação da **T6** da [etapa 4](etapa-4-resiliencia-gemini.md#t6--handler-do-clique-no-botão). Detalha a seção T6 do plano com o que foi decidido na rodada de planejamento de 02/12/2026 (plano do `kally-python`, revisão do `kally-revisor` e respostas do usuário).

**Para quem:** `kally-python` (implementa), `kally-revisor` (revisa o diff contra este documento) e o usuário (testa no Telegram).

**Status:** implementada, com o ajuste da Q8 (06/12/2026), aguardando a revisão e o teste do usuário · **Depende de:** T5 (implementada; ainda não testada pelo usuário) · **Linha de base:** 401 testes passando · **Depois da T6:** 453 testes passando · **Depois do ajuste da Q8:** 460 testes passando.

Em caso de conflito, valem nesta ordem: [etapa-4-decisoes.md](etapa-4-decisoes.md), RN-017, o plano da etapa 4 e este documento. Se o código atual contradisser este documento, **pare e pergunte**.

---

## 1. Escopo

**Entra:**
1. `botao_tentar` em `handlers.py`: o clique repete o `/r` que falhou e edita a mensagem de falha.
2. `ler_callback_tentar` (função pura) e `_sem_falhar` (chamadas ao Telegram que não podem interromper o clique).
3. `tratar_erro`: num clique em `tentar:`, o aviso de erro edita a mensagem do bot em vez de responder a ela.
4. `CallbackQueryHandler` no `main.py`.
5. Testes novos em `tests/test_botao_tentar.py`, no `test_handlers.py` (filtro) e no Postgres real.

**Fica fora:**
- **T7:** limpeza da seção "O Gemini falha" do `exemplos.md`, comentários de decisões substituídas, remoção das pendências herdadas do `andamento.md`.
- **Não muda:** `app/gemini.py`, `app/db.py`, `filtrar_chats`, prompt, banco, migrações, `.env.example` e `requirements.txt`.

## 2. Regras e decisões cobertas

| Ref. | Como a T6 atende |
|---|---|
| RN-001 | A validade compara instantes com fuso (UTC); o "hoje" da resposta é o de São Paulo. |
| RN-002 | O `filtrar_chats` barra o clique em chat não autorizado antes do `botao_tentar` (pelo `effective_chat`), sem `answer` (Q4). |
| RN-007 / P8 | O clique grava com o `momento` guardado no pedido (o `message.date` do `/r`), nunca com o horário do clique. |
| RN-013 | Banco fora do ar no clique: a mensagem "Tentando de novo…" vira o texto de banco fora do ar (via `tratar_erro`). |
| RN-017 | Fluxo completo do botão. |
| P7 | Pedido inexistente ou com mais de 7 dias: `Esse pedido expirou. Mande o /r de novo.` e o botão sai. |
| P9 | Outra pessoa: `Só {nome} pode tentar novamente.` só para ela; o pedido fica intacto. |
| P10 / D-047 | Sem `await` entre o `pendentes.get` e o `retirar_pendente`; a mensagem vira `Tentando de novo…` sem botão. Sem `block=False`. |
| P11 | Sucesso ou nenhum alimento: edita para o texto, sem botão. `FalhaGemini`: o pedido volta **antes** da edição com o botão. Banco ou inesperado: o pedido não volta. |
| D-049 | O "digitando…" vem do `processar_refeicao`, sem código novo. |
| D-050 | Textos "Tentar novamente". |

## 3. Decisões tomadas

Respostas do usuário em 02/12/2026, com o parecer do revisor:

| # | Decisão |
|---|---|
| Q1 | **Todos** os `answer()` (inclusive o aviso ao não dono e o do callback inválido), a remoção do botão no expirado e a edição para `Tentando de novo…` passam por `_sem_falhar`: uma falha vai para o log (só o tipo do erro) e o clique segue. As edições finais (resposta, nenhum alimento, falha com botão) **não** passam: o erro sobe para o `tratar_erro`. |
| Q2 | `tratar_erro` confere o `update.callback_query` **primeiro**, sem tocar no `effective_message` nesse caso (com uma `InaccessibleMessage`, o PTB emitiria um aviso). Clique com `data` começando por `tentar:` e `message` presente → `context.bot.edit_message_text(texto, chat_id=..., message_id=...)`, sem botão. Qualquer outro caso → como antes (`effective_message.reply_text`). Tudo dentro do mesmo `try/except` que registra a falha no log. |
| Q3 | Se a edição final falhar **depois** de gravar, o erro sobe para o `tratar_erro`, que tenta editar para `Algo deu errado. Tente de novo em instantes.`. A refeição fica gravada e o pedido não volta. Aceito. |
| Q4 | Clique em chat não autorizado: barrado pelo `filtrar_chats`, sem `answer` (o Telegram mostra o reloginho por alguns segundos). Aceito; só ganha teste. |
| Q5 | Testes num arquivo novo, `tests/test_botao_tentar.py`. `criar_item`, `linha_base` e o banco falso do `/r` foram para o `conftest.py`; o banco falso virou `banco_falso_r`, para não colidir com o `banco_falso` do `test_peso.py`. Fixture `relogio`: `datetime.now(tz)` do `handlers` devolve `relogio.agora.astimezone(tz)` (começa em `AGORA`). |
| Q6 | Teste incluído: a edição com falha e botão falhando depois de o pedido voltar → o pedido continua guardado. |
| Q7 | O `answer()` só sai depois de decidir o caso (aviso ao não dono, expirado ou dono). O aviso ao não dono usa o `show_alert` padrão (aviso rápido no topo). As edições usam `context.bot.edit_message_*` com `chat_id` e `message_id`, e não `query.edit_*`, que não funciona com `InaccessibleMessage`. |
| Q8 | **06/12/2026**, ressalva da revisão da T6 ([plano do ajuste](etapa-4-t6-ajuste-nao-modificada.md)). Na nova falha, o 'message is not modified' da edição com o botão conta como sucesso, porque a mensagem já é a falha com o botão. Qualquer outro erro sobe para o `tratar_erro`, como na Q1. O caso vai para o log em `warning`. |

## 4. Código

### 4.1 `app/handlers.py`

- `_CALLBACK_TENTAR = re.compile(r"tentar:(\d+)", re.ASCII)`.
- `ler_callback_tentar(dados: str | None) -> int | None`: `fullmatch`; `tentar:`, `tentar:abc`, `tentar:1:2`, `tentar:-1` e afins são `None`.
- `_sem_falhar(acao: Awaitable, descricao: str) -> None`: `await` dentro de `try`; `Exception` vira `logger.warning("%s falhou: %s", descricao, type(erro).__name__)`. `CancelledError` continua subindo.
- `botao_tentar(update, context)`, nesta ordem:
  1. `query = update.callback_query`; `chat_id = update.effective_chat.id`; `mensagem_id = query.message.message_id` (a mensagem do bot); `pendentes = context.bot_data.setdefault("pendentes", {})`.
  2. `callback_data` inválido → `logger.warning` com o `callback_data`, `answer()` sem texto, encerra.
  3. `chave = (chat_id, message_id do /r)`; `agora = datetime.now(timezone.utc)`.
  4. Pedido existe, não venceu e `query.from_user.id != pendente["telegram_id"]` → `answer(TEXTO_SO_O_DONO.format(nome=pendente["nome"]))`, encerra.
  5. `retirar_pendente` (sem `await` desde o passo 4). `None` → `answer(TEXTO_PEDIDO_EXPIRADO)` e `edit_message_reply_markup` sem teclado; encerra.
  6. `answer()`; edição para `TEXTO_TENTANDO_DE_NOVO`, sem teclado.
  7. `processar_refeicao(context, chat_id, telegram_id, nome, descricao, texto_limpo, momento)`, tudo do pedido.
  8. `FalhaGemini` → `guardar_pendente(pendentes, chave, pendente, agora)` e edição para `TEXTO_FALHA_GEMINI` com `teclado_tentar(message_id do /r)`. Se essa edição der `BadRequest` "message is not modified", é sucesso: `logger.warning` e encerra (Q8); qualquer outro erro sobe. Sucesso ou nenhum alimento → edição para o texto devolvido, sem teclado. Banco ou inesperado → sobe.
- `eh_mensagem_nao_modificada(erro) -> bool` (função pura, Q8): `BadRequest` com "message is not modified" na mensagem, sem diferenciar maiúsculas.
- `tratar_erro`: Q2.

O clique **não** chama `salvar_usuario`: o `/r` já salvou o dono.

### 4.2 `app/main.py`

```python
app.add_handler(CallbackQueryHandler(handlers.botao_tentar, pattern=r"^tentar:"))
```

Sem `block=False` (D-047). O `filtrar_chats` (grupo -1) continua rodando antes.

## 5. Testes

Rodar com `docker compose run --rm bot pytest`. Resultado: **453 passando** (401 + 52 novos). Com o ajuste da Q8: **460 passando** (453 + 7 novos).

### 5.1 `tests/conftest.py`

- `criar_item`, `linha_base` e `banco_falso_r` (vindos do `test_refeicao.py`); constantes `MOMENTO_PADRAO`, `AGORA` e `MENSAGEM_DO_BOT` (50).
- `RequisicaoFalsa`: `answerCallbackQuery` → `respostas_clique`; `editMessageText` → `edicoes` (chat, mensagem, texto, teclado); `editMessageReplyMarkup` → `botoes_removidos`. Os três também vão para `eventos`. Falhas com erro 400: `falhar_respostas_clique`, `falhar_remover_botao` e `falhar_edicoes` (conjunto de textos). `nao_modificadas` (conjunto de textos, Q8): a edição é registrada e recusada com o "message is not modified" do Telegram; se o texto estiver também em `falhar_edicoes`, vale o `falhar_edicoes`.
- `bot_teste.clicar(dados, mensagem_id=50, chat_id=..., usuario=..., acessivel=True)`: entrega um clique; com `acessivel=False`, a mensagem chega como `InaccessibleMessage`.
- Fixture `relogio` (Q5).

### 5.2 `tests/test_botao_tentar.py` (novo)

| Grupo | O que verifica |
|---|---|
| `ler_callback_tentar` | Válidos (1, 42, 2⁶³−1) e inválidos (`tentar:`, `abc`, `1:2`, `-1`, espaço, outro prefixo, dígito não ASCII, `None`); lê o callback do próprio teclado. |
| Registro | Um `CallbackQueryHandler`, `botao_tentar`, padrão `^tentar:`, sem `block=False`. |
| Dono | Edita para `Tentando de novo…` e para a resposta, sem botão e sem mensagem nova; Gemini com o texto limpo; grava com a descrição original e o dono do pedido; pedido sai. Ordem: `answer`, `Tentando de novo…`, "digitando…", Gemini, resposta. |
| Data | Clique no dia seguinte grava em 31/10 23:50 e responde `total de 31/10`; com exatamente 7 dias ainda vale. |
| Mensagem inacessível | O clique funciona com `InaccessibleMessage`. |
| Nenhum alimento | Edita para o texto, sem botão, sem gravar, sem pedido. |
| Nova falha | Edita para a falha com o botão `tentar:1`; o mesmo pedido volta; um novo clique dá certo. Com a edição falhando, o pedido continua guardado (Q6). Com a edição para `Tentando de novo…` falhando e a edição com o botão recusada por "message is not modified": nada de `Algo deu errado…`, nenhuma mensagem nova, pedido guardado, warning no log, e um novo clique registra (Q8). |
| Banco fora / inesperado | Edita para o texto do erro, sem botão; o pedido não volta. Edição final falhando depois de gravar → `Algo deu errado…` (Q3). |
| `_sem_falhar` | `answer` do dono e edição para `Tentando de novo…` falhando não impedem o registro (log). `eh_mensagem_nao_modificada` (Q8): `True` para o `BadRequest` cru da API, sem o prefixo e em minúsculas; `False` para outro `BadRequest`, `TimedOut` e `ValueError` com o mesmo texto. |
| Outra pessoa (P9) | `Só João pode tentar novamente.`, nada editado, Gemini não chamado, pedido intacto; o dono ainda consegue depois. Com o `answer` falhando, nada é editado e o pedido fica (Q1). |
| Expirado (P7) | Sem pedido: aviso e botão removido, nessa ordem. Vencido (dono ou outra pessoa): aviso, botão removido, pedido sai da memória. Com o Telegram falhando nos dois, o botão é tirado mesmo assim e nada sobe ao `tratar_erro`. |
| Duplo clique (P10) | Em fila: registra uma vez e o segundo recebe o expirado. Sem contar com a fila: um segundo clique enquanto o primeiro espera o Gemini já não encontra o pedido. |
| Filtro e callback | Chat não autorizado: nada acontece e o pedido fica (Q4). Callback malformado: só `answer()`, log, pedido intacto; com o `answer` falhando, nada quebra. Outro prefixo (`apagar:1`) não chega ao handler. |
| `tratar_erro` | Num clique `tentar:` (acessível ou não), edita a mensagem do bot sem passar pelo `effective_message` (nenhum aviso do PTB). Em outro botão, responde como antes. Edição falhando → só log. |

### 5.3 `tests/test_handlers.py`

`filtrar_chats` com updates de clique reais do PTB: chat autorizado passa; não autorizado é barrado, com mensagem acessível ou não.

### 5.4 `tests/test_banco_refeicao.py` (Postgres real)

- `/r` com o Gemini fora em 31/10 23:50, clique em 01/11 08:00 e duplo clique: uma refeição, com data e hora do `/r`, a descrição original e `total de 31/10`.
- Clique com a conexão perdida de verdade (pool fechado): texto de banco fora do ar, sem botão, pedido não volta, nada gravado.

### 5.5 Ajustes

- `test_refeicao.py`: passa a importar `criar_item` e `linha_base` do `conftest.py` e a usar `banco_falso_r`. Os testes não mudaram o que verificam.

## 6. Observação

O `filtrar_chats` lê o `effective_message` de todo update. Num clique em mensagem inacessível, o PTB emite um aviso (`PTBUserWarning`) nesse ponto. É só um aviso no log e o filtro funciona (decide pelo `effective_chat`); não foi mudado nesta task.

## 7. Docs

- Este documento.
- `etapa-4-resiliencia-gemini.md`: link "Detalhes e decisões" na T6 e nota de ajuste.
- `andamento.md`: "em andamento, T6" e "Última atualização: 02/12/2026".
- Rótulo "Tentar novamente" alinhado nos docs ([D-050](../decisoes.md#d-050--rótulo-do-botão-tentar-novamente)).

## 8. Pronto quando

- [x] `botao_tentar`, `ler_callback_tentar`, `_sem_falhar` e o ajuste do `tratar_erro` como na seção 4.
- [x] `CallbackQueryHandler` no `main.py`, sem `block=False`.
- [x] `docker compose run --rm bot pytest` passa, resultado real informado (453; 460 com o ajuste da Q8).
- [x] Ajuste da Q8 ("message is not modified" na nova falha) implementado, conforme o [plano do ajuste](etapa-4-t6-ajuste-nao-modificada.md).
- [x] Nenhuma mudança em `app/gemini.py`, `app/db.py`, banco ou migrações.
- [x] Docs da seção 7 atualizados.
- [x] Revisão do `kally-revisor` (06/12/2026: T6 aprovada com ressalva; a ressalva foi tratada no ajuste da Q8, aprovado sem achados).
- [ ] Teste do usuário no Telegram (também cobre a T5, ainda não testada).
- [ ] Nenhum commit (o usuário faz).

## 9. Como testar no Telegram

Os comandos abaixo são para o PowerShell e não têm aspas duplas internas. Os dos passos 3 e 7 funcionam igual no bash; o do passo 10 usa `''` (aspas simples escapadas do PowerShell).

1. `docker compose restart bot` e `docker compose logs -f bot`.
2. `/r 150 g de arroz e 2 ovos`: registro normal, **sem** botão.
3. **Bloquear o Gemini** dentro do container:
   ```
   docker compose exec -u root bot sh -c 'echo 127.0.0.1 generativelanguage.googleapis.com >> /etc/hosts'
   ```
4. `/r 1 banana`: depois das tentativas (~10 s), `Não consegui estimar agora. Nada foi registrado.` com o botão `🔄 Tentar novamente`.
5. Com o Gemini ainda bloqueado, aperte o botão: a mensagem vira `Tentando de novo…` e volta à falha com o botão.
6. A outra pessoa aperta o botão: aparece só para ela `Só <nome> pode tentar novamente.`; a mensagem não muda.
7. **Desbloquear o Gemini:**
   ```
   docker compose exec -u root bot sh -c 'grep -v generativelanguage /etc/hosts > /tmp/hosts && cat /tmp/hosts > /etc/hosts'
   ```
8. Aperte o botão: a mesma mensagem vira a resposta do registro, com o total certo, e o botão some da mensagem. Um duplo clique rápido registra uma vez só.
9. Faça outra falha (passos 3, 4 e 7), rode `docker compose restart bot` e aperte o botão: aviso de expirado e o botão some.
10. No banco, a refeição do passo 8 tem a data e a hora do `/r` (não do clique):
    ```
    docker compose exec db sh -c 'psql -U $POSTGRES_USER -d $POSTGRES_DB -c ''SELECT id, data, hora, descricao, kcal FROM refeicoes ORDER BY id DESC LIMIT 3'''
    ```
