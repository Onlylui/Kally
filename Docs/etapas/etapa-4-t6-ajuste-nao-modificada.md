# Etapa 4, T6: ajuste do "message is not modified"

Plano de implementação do ajuste pedido pela revisão da [T6](etapa-4-t6-implementacao.md). Foi montado pelo `kally-python` e revisado pelo `kally-revisor` em 06/12/2026, que o aprovou com ajustes. Os ajustes já estão incorporados abaixo.

**Para quem:** `kally-python` (implementa), `kally-revisor` (revisa o diff contra este documento) e o usuário (decide as perguntas da seção 7).

**Status:** ✅ implementado e aprovado pelo `kally-revisor` em 06/12/2026, sem achados · **Depende de:** T6 (commit `0cf68ec`) · **Linha de base:** 453 testes passando · **Depois do ajuste:** 460 testes passando (453 + 7 novos), com `docker compose run --rm bot pytest`.

---

## 1. O problema

Em `botao_tentar` (`app/handlers.py:543-566`):

1. O dono aperta **🔄 Tentar novamente**.
2. A edição para `Tentando de novo…` falha, por exemplo por uma oscilação de rede. O `_sem_falhar` só registra no log, então a mensagem continua mostrando a falha com o botão.
3. O Gemini falha de novo. O pedido volta com `guardar_pendente` (P11), e o bot edita a mensagem para `TEXTO_FALHA_GEMINI` com `teclado_tentar(r_id)`.
4. A mensagem **já tem** exatamente esse texto e esse teclado. O Telegram recusa com `BadRequest: Message is not modified`.
5. O erro sobe para o `tratar_erro`, que troca a mensagem pelo `TEXTO_ERRO_INESPERADO`, **sem botão**.

**Consequência:** nada é gravado errado, mas o pedido guardado fica sem botão para usá-lo até vencer ou até o bot reiniciar. A pessoa precisa mandar o `/r` de novo.

Só esse ramo corre o risco. Nas outras edições finais (resposta do registro, nenhum alimento), o texto nunca é igual ao que a mensagem já tem.

## 2. Alternativas consideradas

| # | Alternativa | Veredito |
|---|---|---|
| **A** | No ramo `FalhaGemini`, `try/except BadRequest`. Se for "not modified", trata como sucesso (log e `return`); senão, `raise` | ✅ **Escolhida.** É a menor mudança e fica no lugar do problema. Mantém a Q1 (qualquer outro erro sobe para o `tratar_erro`) e a Q6 |
| B | Função `_editar` que ignora "not modified" em todas as edições finais | ❌ Abstração para um caso que só acontece em uma edição |
| C | Ignorar "not modified" no `tratar_erro` | ❌ Trata longe da causa e esconderia o mesmo erro vindo de outros handlers |
| D | Pôr a edição final do `FalhaGemini` dentro do `_sem_falhar` | ❌ Contradiz a Q1 e quebra o teste da Q6. Com outro erro, a mensagem poderia ficar presa em `Tentando de novo…` |
| E | O `_sem_falhar` devolve `bool`; se a edição para `Tentando…` falhou, pula a edição final | ❌ Frágil: num `TimedOut` o Telegram pode ter aplicado a edição, e a mensagem ficaria presa em `Tentando de novo…` sem botão |

## 3. Primeiro passo: conferir o PTB instalado

Nem o `kally-python` nem o `kally-revisor` conseguiram abrir o `python-telegram-bot==22.8` instalado, porque o Docker estava desligado. Antes de escrever código, rodar:

```bash
docker compose run --rm bot python -c "from telegram.error import BadRequest; print(repr(BadRequest('Bad Request: message is not modified: x').message))"
```

O esperado é `'Message is not modified: x'`. O `TelegramError.__init__` tira o prefixo `Bad Request: ` e aplica `.capitalize()`. Se a saída for outra, **pare e ajuste a função da seção 4** antes de seguir.

**Conferido em 06/12/2026:** a saída no container foi `'Message is not modified: x'`, igual à esperada. A função da seção 4 ficou como planejada.

## 4. Mudanças em `app/handlers.py`

1. Import: `from telegram.error import BadRequest`. É do próprio PTB, então não entra dependência nova.
2. Função pura nova, logo depois do `_sem_falhar`:

   ```python
   def eh_mensagem_nao_modificada(erro: BaseException) -> bool:
       """O Telegram recusa a edição que deixaria a mensagem igual ("message is not modified")."""
       return isinstance(erro, BadRequest) and "message is not modified" in erro.message.lower()
   ```

3. Ramo `except gemini.FalhaGemini` do `botao_tentar` (hoje nas linhas 558-567):

   ```python
       except gemini.FalhaGemini:
           # P11: o pedido volta antes da edição; se a edição falhar, ele continua guardado.
           guardar_pendente(pendentes, chave, pendente, agora)
           try:
               await context.bot.edit_message_text(
                   TEXTO_FALHA_GEMINI,
                   chat_id=chat_id,
                   message_id=mensagem_id,
                   reply_markup=teclado_tentar(r_id),
               )
           except BadRequest as erro:
               # Q8: se a edição para "Tentando de novo…" falhou, a mensagem já é a falha com
               # o botão e o Telegram recusa a edição igual. É o resultado esperado (P11).
               # Qualquer outro erro sobe para o tratar_erro (Q1).
               if not eh_mensagem_nao_modificada(erro):
                   raise
               logger.warning("Edição para a falha com botão: a mensagem já estava igual")
           return
   ```

**Não mudam:** o `tratar_erro`, o `_sem_falhar`, o `teclado_tentar` e as outras edições finais.

## 5. Testes

### 5.1 `tests/conftest.py` (`RequisicaoFalsa`)

- Opção nova `nao_modificadas: set[str]`, vazia por padrão.
- No `editMessageText`, se o texto estiver no conjunto:
  - a edição é registrada em `edicoes` e `eventos`, no mesmo padrão do `falhar_edicoes`;
  - a resposta é `_erro_400("Bad Request: message is not modified: specified new message content and reply markup are exactly the same as a current content and reply markup of the message")`, e quem monta o `BadRequest` é o PTB instalado.
- Atualizar a docstring da classe. Ela deve dizer qual opção vale quando o mesmo texto está em `falhar_edicoes` e em `nao_modificadas`, ou que as duas não podem se sobrepor.

### 5.2 `tests/test_botao_tentar.py`

1. **`test_nova_falha_com_tentando_de_novo_falhando_mantem_o_botao`**, o cenário da seção 1.
   - **Preparo:** `/r` com falha; `gemini_falso.erro = FalhaGemini()`; `falhar_edicoes = {TEXTO_TENTANDO_DE_NOVO}`; `nao_modificadas = {TEXTO_FALHA_GEMINI}`.
   - **Verifica:**
     - `edicoes == [edicao(TEXTO_TENTANDO_DE_NOVO), edicao(TEXTO_FALHA_GEMINI, teclado_esperado(1))]`, sem `TEXTO_ERRO_INESPERADO`;
     - `enviadas == [TEXTO_FALHA_GEMINI]`, ou seja, só a do `/r` original e nenhuma mensagem nova;
     - o pedido continua guardado e igual;
     - `"Erro ao processar um update"` não aparece no `caplog.text`;
     - o warning novo aparece no log, com `caplog.at_level(logging.WARNING, ...)` como nos testes vizinhos.
   - **Depois:** com o Gemini certo e sem falha no Telegram, um novo clique registra a refeição: `edicoes[-1] == edicao(RESPOSTA_OK)`, 1 refeição gravada e nenhum pedido guardado.
2. **`test_eh_mensagem_nao_modificada`** (parametrizado):
   - `True`:
     - `BadRequest("Bad Request: message is not modified: ...")`, a forma crua que vem da API, para passar pela retirada do prefixo;
     - `BadRequest("Message is not modified: ...")`;
     - a mesma em minúsculas.
   - `False`:
     - `BadRequest("Message can't be edited")`;
     - `TimedOut()`;
     - `ValueError("message is not modified")` (texto certo, classe errada).
3. **Sem mudar:** `test_pedido_volta_antes_da_edicao_que_falha` (`tests/test_botao_tentar.py:228`). Ele passa a provar que só o "not modified" é absorvido e que o resto continua indo ao `tratar_erro` (Q1/Q6). Ganha um comentário de uma linha dizendo isso.

São cerca de 7 casos novos. O número real sai de `docker compose run --rm bot pytest`.

## 6. Docs

- **`Docs/etapas/etapa-4-t6-implementacao.md`:**
  - seção 3: nova linha **Q8**, com a data e a origem (ressalva da revisão da T6). Texto: "Na nova falha, o 'message is not modified' da edição com o botão conta como sucesso, porque a mensagem já é a falha com o botão. Qualquer outro erro sobe para o `tratar_erro`, como na Q1."
  - seção 4.1, passo 8: citar a Q8;
  - seção 5.1: a opção `nao_modificadas`;
  - seção 5.2: na linha "Nova falha", o cenário novo; na linha `_sem_falhar`, o teste;
  - contagem de testes no cabeçalho e na seção 5;
  - checklist: marcar a revisão do `kally-revisor` depois da revisão deste ajuste.
- **`Docs/andamento.md`:** "Última atualização" com a data do dia e uma linha dizendo que a ressalva da revisão da T6 foi tratada. A etapa continua "em andamento, T6".
- **`Docs/decisoes.md`:** sem D- nova, porque é detalhe de implementação dentro da P11 (ver a pergunta 3).

## 7. Perguntas para o usuário

| # | Pergunta | Recomendação (`kally-python` e `kally-revisor`) |
|---|---|---|
| 1 | Confirma a alternativa A? | Sim |
| 2 | Nível do log quando a mensagem já estava igual | `warning`, como o `_sem_falhar`. É um caso raro, que só aparece depois de outra falha |
| 3 | A Q8 fica só no doc da T6 ou também ganha uma D- no `decisoes.md`? | Só no doc da T6 |
| 4 | O ajuste entra na revisão atual da T6 ou numa rodada separada? | Na revisão atual: é a ressalva da própria T6 e é uma mudança pequena |

**Decisão do usuário (06/12/2026):** seguiu as quatro recomendações. Alternativa A; log em `warning`; a Q8 fica só no doc da T6, sem D- nova no `decisoes.md`; o ajuste entra na revisão atual da T6.

## 8. Riscos

- **Texto do erro não conferido no PTB 22.8.** A seção 3 confere isso antes de implementar. O teste integrado (5.2, item 1) também passa pelo PTB real.
- **O Telegram mudar o texto um dia.** O comportamento volta ao de hoje (erro genérico sem botão). Nada é gravado errado.
- **Ramo do expirado.** O `edit_message_reply_markup` sem teclado também pode dar "not modified" se a mensagem já não tiver botão. Esse caso já passa pelo `_sem_falhar` e só vai para o log, então fica fora do escopo.

## 9. Pronto quando

- A seção 3 conferida no container.
- Os testes passando com `docker compose run --rm bot pytest`, com o número real informado.
- O `kally-revisor` revisou o diff contra este documento.
- Os docs da seção 6 atualizados.
