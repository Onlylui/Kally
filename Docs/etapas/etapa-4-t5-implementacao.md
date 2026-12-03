# Etapa 4 · T5 — Pedidos que falharam em memória e botão "Tentar novamente"

Documento de implementação da **T5** da [etapa 4](etapa-4-resiliencia-gemini.md#t5--pendentes-em-memória-e-botão-na-falha). Detalha a seção T5 do plano com o que foi decidido na rodada de planejamento de 01/12/2026 (plano do `kally-python`, revisão do `kally-revisor` e respostas do usuário).

**Para quem:** `kally-python` (implementa), `kally-revisor` (revisa o diff contra este documento) e o usuário (testa no Telegram).

**Status:** implementada, aguardando a revisão e o teste do usuário · **Depende de:** T4 (aprovada pelo usuário em 01/12/2026) · **Linha de base:** 373 testes passando · **Depois da T5:** 401 testes passando.

Em caso de conflito, valem nesta ordem: [etapa-4-decisoes.md](etapa-4-decisoes.md), RN-017, o plano da etapa 4 e este documento. Se o código atual contradisser este documento, **pare e pergunte**.

---

## 1. Escopo

**Entra:**
1. Textos novos da etapa 4 em `handlers.py`, iguais ao `exemplos.md`; o `TEXTO_FALHA_GEMINI` passa a ser o da etapa 4.
2. Pedidos que falharam guardados em memória (`bot_data["pendentes"]`), com validade de 7 dias.
3. O teclado com o botão `🔄 Tentar novamente`.
4. No `/r`, só na `FalhaGemini`: guardar o pedido e responder com o texto novo e o botão.
5. `andamento.md` em "em andamento, T5"; o doc da T4 marcado como aprovado.

**Fica fora:**
- **T6:** `botao_tentar`, `CallbackQueryHandler` no `main.py`, ajustes no `tratar_erro` e no `filtrar_chats`. Ao fim da T5, **apertar o botão não faz nada**.
- **T7:** limpeza da seção "O Gemini falha" do `exemplos.md` e comentários de decisões substituídas.
- **Não muda:** `app/main.py`, `app/gemini.py`, prompt, banco, migrações, `.env.example` e `requirements.txt`.

## 2. Regras e decisões cobertas

| Ref. | Como a T5 atende |
|---|---|
| RN-001 | A validade compara dois instantes com fuso (UTC); não depende do fuso do sistema. |
| RN-002 | O filtro de chats continua antes de tudo: chat não autorizado não chega ao `/r` e não guarda pedido. |
| RN-007 / P8 | O pedido guarda o `message.date` do `/r` (`momento`), para o clique da T6 gravar com a data original. |
| RN-017 / P5 | Só a falha do Gemini (tentativas esgotadas, fora do schema, item inválido) traz o botão. Vazio, longo, nenhum alimento, banco fora do ar e erro inesperado continuam sem botão. |
| P6 | Chave `(chat_id, message_id do /r)`, `callback_data = tentar:<message_id>`, campos `telegram_id`, `nome`, `descricao`, `texto_limpo`, `momento`. Só em memória. |
| P7 | `VALIDADE_PENDENTE = 7 dias`; vencidos são limpos quando um novo pedido é guardado; `retirar_pendente` devolve `None` para vencido. |
| P10 / D-047 | `retirar_pendente` é síncrona: a T6 retira o pedido antes de qualquer `await`. |
| P11 | Devolver o pedido na falha do clique = `guardar_pendente` com o mesmo dicionário (testado). |

## 3. Decisões tomadas

Respostas do usuário em 01/12/2026, com o parecer do revisor:

| # | Decisão |
|---|---|
| Q1 | No `/r`, o `agora` usado para limpar os vencidos é o `mensagem.date` do `/r` novo. No clique (T6), o `agora` será `datetime.now(timezone.utc)`. |
| Q2 | Assinaturas: `guardar_pendente(pendentes, chave, pendente, agora)`, que recebe o dicionário pronto, e `retirar_pendente(pendentes, chave, agora) -> dict \| None`. **Não** existe `devolver_pendente`. Isso desvia da assinatura listada no plano da etapa (há uma nota lá). |
| Q3 | Com exatamente 7 dias o pedido ainda vale (`>`); com 7 dias e 1 s, venceu. |
| Q4 | O id de quem mandou o `/r` fica no campo `telegram_id` (nome de P6, do `banco.dbml` e do `db.py`). |
| Q5 | A T4 foi testada e aprovada pelo usuário em 01/12/2026. |
| Q6 | Os testes puros ficam num arquivo novo, `tests/test_pendentes.py`. |
| Q7 | Aviso para a T6 (seção 6), sem código na T5. |

## 4. Código (`app/handlers.py`)

### 4.1 Textos e constante

```python
TEXTO_FALHA_GEMINI = "Não consegui estimar agora. Nada foi registrado."
TEXTO_TENTANDO_DE_NOVO = "Tentando de novo…"            # "…" = U+2026
TEXTO_PEDIDO_EXPIRADO = "Esse pedido expirou. Mande o /r de novo."
TEXTO_SO_O_DONO = "Só {nome} pode tentar novamente."
ROTULO_TENTAR = "🔄 Tentar novamente"                     # 🔄 = U+1F504

VALIDADE_PENDENTE = timedelta(days=7)                   # P7
```

`TEXTO_TENTANDO_DE_NOVO`, `TEXTO_PEDIDO_EXPIRADO` e `TEXTO_SO_O_DONO` só serão usados na T6.

### 4.2 Pedidos guardados

- **Onde:** `context.bot_data.setdefault("pendentes", {})`.
- **Chave:** `(chat_id, message_id do /r)`.
- **Valor:** `{"telegram_id", "nome", "descricao", "texto_limpo", "momento"}`. A `descricao` fica como a pessoa escreveu (vai para o banco); o `texto_limpo` é o que vai ao Gemini; `momento` é o `message.date` (UTC).

Funções:
- `_vencido(pendente, agora) -> bool`: `agora - pendente["momento"] > VALIDADE_PENDENTE`.
- `guardar_pendente(pendentes: dict, chave: tuple[int, int], pendente: dict, agora: datetime) -> None`: lista as chaves vencidas, apaga cada uma e depois grava (ou sobrescreve) o pedido.
- `retirar_pendente(pendentes: dict, chave: tuple[int, int], agora: datetime) -> dict | None`: faz `pop` (o pedido sai da memória mesmo vencido) e devolve `None` se não existia ou venceu. Síncrona, sem `await`.
- `teclado_tentar(message_id: int) -> InlineKeyboardMarkup`: um botão, `ROTULO_TENTAR`, `callback_data=f"tentar:{message_id}"`. No pior caso (`message_id` de 64 bits), 26 bytes, abaixo do limite de 64.

### 4.3 `comando_r`

No `except gemini.FalhaGemini`:
1. `pendentes = context.bot_data.setdefault("pendentes", {})`;
2. `guardar_pendente(pendentes, (chat.id, mensagem.message_id), {...}, mensagem.date)`, **antes** da resposta: se o envio falhar, o pedido já está guardado;
3. `reply_text(TEXTO_FALHA_GEMINI, reply_markup=teclado_tentar(mensagem.message_id))`.

Os outros caminhos não mudam. Nenhum SQL novo.

## 5. Testes

Rodar com `docker compose run --rm bot pytest`. Resultado: **401 passando** (373 + 28 novos).

### 5.1 `tests/conftest.py`

- `RequisicaoFalsa.teclados`: o `reply_markup` de cada `sendMessage` (dict) ou `None`, alinhado com `enviadas`.
- `RequisicaoFalsa.falhar_mensagens`: o `sendMessage` é registrado e devolve erro 400 (para provar que o pedido é guardado antes da resposta).

### 5.2 `tests/test_pendentes.py` (novo, funções puras, datas fixas em UTC)

| Teste | O que verifica |
|---|---|
| `test_validade_de_7_dias` | `VALIDADE_PENDENTE == timedelta(days=7)`. |
| `test_guardar_usa_a_chave_e_os_campos_recebidos` | O dicionário fica sob a chave recebida. |
| `test_retirar_devolve_e_remove` | Devolve o pedido e ele sai da memória. |
| `test_retirar_inexistente_devolve_none` | `None`. |
| `test_retirar_duas_vezes_devolve_none_na_segunda` | Duplo clique (P10). |
| `test_com_exatamente_7_dias_ainda_vale` | Q3. |
| `test_com_7_dias_e_1_segundo_venceu_e_sai_da_memoria` | `None` e o pedido saiu. |
| `test_validade_nao_depende_do_fuso_de_agora` | `agora` em UTC-3 dá o mesmo resultado (RN-001). |
| `test_a_chave_separa_chats_e_mensagens` | Mesmo `message_id` em chats diferentes e mensagens diferentes no mesmo chat. |
| `test_guardar_sobrescreve_a_mesma_chave` | A mesma chave fica com o pedido novo. |
| `test_guardar_limpa_os_vencidos` | De 7 d + 1 s, 7 d e 1 h, só o primeiro sai. |
| `test_guardar_sem_vencidos_nao_remove_nada` | Nada sai. |
| `test_guardar_de_novo_o_mesmo_pedido_restaura_ele` | Guardar, retirar e guardar de novo (P11). |
| `test_teclado_tentar_tem_o_rotulo_e_o_callback` | Um botão, `🔄 Tentar novamente`, `tentar:42`. |
| `test_callback_data_cabe_em_64_bytes` | 8, 17 e 26 bytes para `message_id` 1, 2³¹−1 e 2⁶³−1. |

### 5.3 `tests/test_refeicao.py`

| Teste | O que verifica |
|---|---|
| `test_textos_do_r` | `TEXTO_FALHA_GEMINI` novo. |
| `test_textos_da_etapa_4` | Os outros três textos e o rótulo, com "…" e 🔄 conferidos pelo código Unicode. |
| `test_falha_do_gemini_mostra_o_botao_e_guarda_o_pedido` | Botão `tentar:1`; pedido com a descrição original (espaços mantidos), o `texto_limpo`, o `momento` em UTC e o `telegram_id`. |
| `test_duas_falhas_guardam_dois_pedidos` | Dois pedidos, de João e de Maria, cada um com o seu botão. |
| `test_pedido_e_guardado_antes_da_resposta` | Com o `sendMessage` falhando, o pedido já está guardado. |
| `test_sem_botao_e_sem_pedido_fora_da_falha_do_gemini` (7 casos) | Vazio, longo, nenhum alimento, banco fora em `salvar_usuario`, `salvar_alimentos` e `registrar_refeicao`, erro inesperado: `teclados == [None]` e nenhum pedido. |
| `test_sucesso_sem_botao` | Registro normal sem botão e sem pedido. |
| `test_chat_nao_autorizado_nao_guarda_pedido` | RN-002: nada respondido, Gemini não chamado, nenhum pedido. |

### 5.4 `tests/test_banco_refeicao.py`

`test_item_invalido_entre_validos_nao_grava_nada` (com o `gemini.estimar` real) também confere o botão `tentar:1` e o pedido guardado.

## 6. Avisos para a T6

1. **Relógio no clique (Q1):** no clique, `agora = datetime.now(timezone.utc)`. Os testes da T6 precisam de um relógio falso (parâmetro ou `monkeypatch`) ou de um `momento` perto da data real; com o `momento` fixo de 2026-11-01 do `bot_teste`, um pedido pode aparecer como vencido.
2. **Ordem dono / vencido (Q7):** só responder `Só {nome} pode tentar novamente.` quando o pedido **existe, não está vencido** e quem clicou não é o dono. Nos outros casos (não existe ou vencido), responder `TEXTO_PEDIDO_EXPIRADO` e tirar o botão. Conferir o dono sem retirar o pedido (olhar `pendentes.get(chave)` e `_vencido`), e só então chamar `retirar_pendente`.
3. **Devolver o pedido (P11):** na `FalhaGemini` do clique, `guardar_pendente(pendentes, chave, pendente, agora)` com o mesmo dicionário retirado. Erro de banco ou inesperado **não** devolve.
4. **Usuário e nome:** usar `telegram_id` e `nome` do pedido, não do `effective_user` (decisão da T4).

## 7. Docs

- Este documento.
- `etapa-4-resiliencia-gemini.md`: link "Detalhes e decisões" na T5 e nota sobre as assinaturas novas.
- `etapa-4-t4-implementacao.md`: status e item de teste do usuário aprovados em 01/12/2026.
- `andamento.md`: "em andamento, T5" e "Última atualização: 01/12/2026".
- `exemplos.md` não muda (a limpeza da seção "O Gemini falha" é da T7).

## 8. Pronto quando

- [x] Textos, `VALIDADE_PENDENTE`, `guardar_pendente`, `retirar_pendente` e `teclado_tentar` com as assinaturas da seção 4.
- [x] O `/r` guarda o pedido e responde com o botão só na falha do Gemini.
- [x] `docker compose run --rm bot pytest` passa, resultado real informado (401).
- [x] Nenhuma mudança em `app/main.py`, `app/gemini.py`, banco ou migrações.
- [x] Docs da seção 7 atualizados.
- [ ] Revisão do `kally-revisor`.
- [ ] Teste do usuário no Telegram.
- [ ] Nenhum commit (o usuário faz).

## 9. Como testar no Telegram

1. `docker compose restart bot` e `docker compose logs -f bot`.
2. `/r 150 g de arroz e 2 ovos`: registro normal, **sem** botão.
3. `/r` vazio, `/r` com mais de 500 caracteres e `/r kkkkk`: os textos de sempre, **sem** botão.
4. **Gemini fora do ar** (bloqueio do `/etc/hosts`, seção 3 do plano da etapa 4):
   ```bash
   docker compose exec -u root bot sh -c 'echo "127.0.0.1 generativelanguage.googleapis.com" >> /etc/hosts'
   ```
5. `/r 1 banana`: depois das tentativas, a resposta é `Não consegui estimar agora. Nada foi registrado.` com o botão `🔄 Tentar novamente`. Nada foi gravado.
6. Apertar o botão: **ainda não faz nada** (o Telegram pode mostrar um reloginho no botão por alguns segundos). O clique é a T6.
7. Desbloquear o Gemini:
   ```bash
   docker compose exec -u root bot sh -c 'grep -v generativelanguage /etc/hosts > /tmp/hosts && cat /tmp/hosts > /etc/hosts'
   ```
