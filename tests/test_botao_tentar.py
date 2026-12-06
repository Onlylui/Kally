"""Clique no botão "🔄 Tentar novamente" (RN-017, P7 a P11), sem Postgres e sem rede.

O relógio é o falso do conftest (`relogio`): o clique usa datetime.now(timezone.utc) para a
validade de 7 dias, e o /r padrão do bot_teste é de 01/11/2026.
"""

import asyncio
import logging
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest
from telegram import Update
from telegram.error import BadRequest, TimedOut
from telegram.ext import CallbackQueryHandler

from app import handlers
from app.gemini import FalhaGemini, RespostaGemini
from app.handlers import (
    TEXTO_BANCO_FORA_DO_AR,
    TEXTO_ERRO_INESPERADO,
    TEXTO_FALHA_GEMINI,
    TEXTO_PEDIDO_EXPIRADO,
    TEXTO_R_NENHUM_ALIMENTO,
    TEXTO_SO_O_DONO,
    TEXTO_TENTANDO_DE_NOVO,
    eh_mensagem_nao_modificada,
    ler_callback_tentar,
    teclado_tentar,
)
from tests.conftest import (
    CHAT_AUTORIZADO,
    CHAT_NAO_AUTORIZADO,
    JOAO,
    MARIA,
    MENSAGEM_DO_BOT,
    MOMENTO_PADRAO,
    criar_item,
)

RESPOSTA_OK = "João: +195 kcal · total hoje: 1.420 kcal\narroz 150 g · 195 kcal"


def teclado_esperado(message_id: int) -> dict:
    return {"inline_keyboard": [[{"text": handlers.ROTULO_TENTAR, "callback_data": f"tentar:{message_id}"}]]}


def edicao(texto: str, teclado: dict | None = None) -> dict:
    """Edição esperada na mensagem do bot com o botão."""
    return {"chat_id": CHAT_AUTORIZADO, "message_id": MENSAGEM_DO_BOT, "texto": texto, "teclado": teclado}


def pendentes_de(bot_teste) -> dict:
    return bot_teste.app.bot_data.get("pendentes", {})


async def falhar_r(bot_teste, gemini_falso, texto="/r arroz", momento=MOMENTO_PADRAO, usuario=(JOAO, "João")) -> dict:
    """Manda um /r com o Gemini falhando e deixa o Gemini pronto para dar certo no clique.

    Devolve o pedido guardado. O primeiro update do bot_teste tem message_id 1 (tentar:1).
    """
    gemini_falso.erro = FalhaGemini()
    assert await bot_teste.enviar(texto, momento=momento, usuario=usuario) == [TEXTO_FALHA_GEMINI]
    gemini_falso.erro = None
    gemini_falso.resposta = RespostaGemini(itens=[criar_item()], ignorados=[])
    (pendente,) = pendentes_de(bot_teste).values()
    return pendente


# --- ler_callback_tentar ---

@pytest.mark.parametrize(
    "dados, esperado",
    [("tentar:1", 1), ("tentar:42", 42), ("tentar:9223372036854775807", 2**63 - 1)],
)
def test_le_o_message_id_do_callback(dados, esperado):
    assert ler_callback_tentar(dados) == esperado


@pytest.mark.parametrize(
    "dados",
    [None, "", "tentar:", "tentar:abc", "tentar:1:2", "tentar:-1", "tentar: 1", "tentar:1 ", "outro:1", "tentar:١"],
)
def test_callback_invalido_devolve_none(dados):
    assert ler_callback_tentar(dados) is None


def test_le_o_callback_do_proprio_teclado():
    dados = teclado_tentar(123).inline_keyboard[0][0].callback_data
    assert ler_callback_tentar(dados) == 123


# --- registro no main.py ---

def test_botao_registrado_com_o_padrao_e_em_fila(bot_teste):
    registrados = [
        handler
        for grupo in bot_teste.app.handlers.values()
        for handler in grupo
        if isinstance(handler, CallbackQueryHandler)
    ]
    assert len(registrados) == 1
    handler = registrados[0]
    assert handler.callback is handlers.botao_tentar
    assert handler.pattern.pattern == "^tentar:"
    # D-047: sem block=False. O PTB guarda o padrão como DefaultValue(True).
    assert bool(handler.block) is True


# --- clique do dono (P8, P10, P11) ---

@pytest.mark.asyncio
async def test_clique_do_dono_registra_e_edita_a_mensagem(bot_teste, gemini_falso, banco_falso_r, relogio):
    await falhar_r(bot_teste, gemini_falso, texto="/r  arroz   e feijão ")

    await bot_teste.clicar("tentar:1")

    req = bot_teste.requisicao
    assert req.respostas_clique == [None]
    assert req.edicoes == [edicao(TEXTO_TENTANDO_DE_NOVO), edicao(RESPOSTA_OK)]
    assert req.enviadas == [TEXTO_FALHA_GEMINI]  # nenhuma mensagem nova no grupo
    assert gemini_falso.chamadas == ["arroz e feijão", "arroz e feijão"]
    assert banco_falso_r.usuarios == [(JOAO, "João")]  # só o do /r; o clique não salva de novo
    telegram_id, chat_id, descricao, kcal, _, _, _, data, hora, _ = banco_falso_r.refeicoes[0]
    assert (telegram_id, chat_id, descricao, kcal) == (JOAO, CHAT_AUTORIZADO, "arroz   e feijão ", 195)
    assert (data, hora) == (date(2026, 11, 1), time(12, 0))
    assert pendentes_de(bot_teste) == {}


@pytest.mark.asyncio
async def test_ordem_do_clique(bot_teste, gemini_falso, banco_falso_r, relogio):
    await falhar_r(bot_teste, gemini_falso)
    ja = len(bot_teste.requisicao.eventos)

    await bot_teste.clicar("tentar:1")

    # answer, "Tentando de novo…" sem botão, "digitando…", Gemini e a resposta (P10, D-049).
    assert bot_teste.requisicao.eventos[ja:] == [
        ("resposta_clique", None),
        ("edicao", TEXTO_TENTANDO_DE_NOVO, None),
        ("acao", CHAT_AUTORIZADO, "typing"),
        ("gemini", "arroz"),
        ("edicao", RESPOSTA_OK, None),
    ]


@pytest.mark.asyncio
async def test_clique_no_dia_seguinte_usa_a_data_do_r(bot_teste, gemini_falso, banco_falso_r, relogio):
    # /r em 31/10 às 23:50 de São Paulo; clique em 01/11 às 08:00 (RN-007, P8).
    await falhar_r(bot_teste, gemini_falso, momento=datetime(2026, 11, 1, 2, 50, tzinfo=timezone.utc))
    relogio.agora = datetime(2026, 11, 1, 11, 0, tzinfo=timezone.utc)

    await bot_teste.clicar("tentar:1")

    _, _, _, _, _, _, _, data, hora, _ = banco_falso_r.refeicoes[0]
    assert (data, hora) == (date(2026, 10, 31), time(23, 50))
    assert bot_teste.requisicao.edicoes[-1]["texto"].startswith("João: +195 kcal · total de 31/10: 1.420 kcal")


@pytest.mark.asyncio
async def test_com_exatamente_7_dias_ainda_vale(bot_teste, gemini_falso, banco_falso_r, relogio):
    await falhar_r(bot_teste, gemini_falso)
    relogio.agora = MOMENTO_PADRAO + timedelta(days=7)

    await bot_teste.clicar("tentar:1")

    assert len(banco_falso_r.refeicoes) == 1
    assert bot_teste.requisicao.edicoes[-1]["texto"].startswith("João: +195 kcal · total de 01/11")


@pytest.mark.asyncio
async def test_usa_o_dono_e_o_nome_do_pedido(bot_teste, gemini_falso, banco_falso_r, relogio):
    # O nome de quem clicou pode ter mudado; vale o guardado no pedido (decisão da T4).
    await falhar_r(bot_teste, gemini_falso)

    await bot_teste.clicar("tentar:1", usuario=(JOAO, "Joãozinho"))

    assert banco_falso_r.refeicoes[0][0] == JOAO
    assert bot_teste.requisicao.edicoes[-1]["texto"] == RESPOSTA_OK


@pytest.mark.asyncio
async def test_clique_em_mensagem_inacessivel_funciona(bot_teste, gemini_falso, banco_falso_r, relogio):
    await falhar_r(bot_teste, gemini_falso)

    await bot_teste.clicar("tentar:1", acessivel=False)

    assert bot_teste.requisicao.edicoes == [edicao(TEXTO_TENTANDO_DE_NOVO), edicao(RESPOSTA_OK)]
    assert len(banco_falso_r.refeicoes) == 1


@pytest.mark.asyncio
async def test_clique_sem_alimento_edita_sem_botao(bot_teste, gemini_falso, banco_falso_r, relogio):
    await falhar_r(bot_teste, gemini_falso)
    gemini_falso.resposta = RespostaGemini(itens=[], ignorados=["kkkkk"])

    await bot_teste.clicar("tentar:1")

    assert bot_teste.requisicao.edicoes == [edicao(TEXTO_TENTANDO_DE_NOVO), edicao(TEXTO_R_NENHUM_ALIMENTO)]
    assert banco_falso_r.refeicoes == []
    assert pendentes_de(bot_teste) == {}


# --- nova falha do Gemini no clique (P11) ---

@pytest.mark.asyncio
async def test_nova_falha_devolve_o_pedido_e_o_botao(bot_teste, gemini_falso, banco_falso_r, relogio):
    pendente = await falhar_r(bot_teste, gemini_falso)
    gemini_falso.erro = FalhaGemini()

    await bot_teste.clicar("tentar:1")

    assert bot_teste.requisicao.edicoes == [
        edicao(TEXTO_TENTANDO_DE_NOVO),
        edicao(TEXTO_FALHA_GEMINI, teclado_esperado(1)),
    ]
    assert pendentes_de(bot_teste) == {(CHAT_AUTORIZADO, 1): pendente}
    assert pendentes_de(bot_teste)[(CHAT_AUTORIZADO, 1)]["momento"] == MOMENTO_PADRAO
    assert banco_falso_r.refeicoes == []

    # O pedido devolvido vale para um novo clique, que agora dá certo.
    gemini_falso.erro = None
    await bot_teste.clicar("tentar:1")
    assert bot_teste.requisicao.edicoes[-1] == edicao(RESPOSTA_OK)
    assert len(banco_falso_r.refeicoes) == 1
    assert pendentes_de(bot_teste) == {}


@pytest.mark.asyncio
async def test_pedido_volta_antes_da_edicao_que_falha(bot_teste, gemini_falso, banco_falso_r, relogio):
    # Se a edição com o botão falhar, o pedido já voltou e continua guardado.
    pendente = await falhar_r(bot_teste, gemini_falso)
    gemini_falso.erro = FalhaGemini()
    bot_teste.requisicao.falhar_edicoes = {TEXTO_FALHA_GEMINI}

    await bot_teste.clicar("tentar:1")

    assert pendentes_de(bot_teste) == {(CHAT_AUTORIZADO, 1): pendente}
    # O erro da edição sobe para o tratar_erro, que tenta avisar na mesma mensagem.
    # Q8: só o "message is not modified" é absorvido; este outro BadRequest ainda sobe (Q1/Q6).
    assert bot_teste.requisicao.edicoes[-1] == edicao(TEXTO_ERRO_INESPERADO)


@pytest.mark.asyncio
async def test_nova_falha_com_tentando_de_novo_falhando_mantem_o_botao(
    bot_teste, gemini_falso, banco_falso_r, relogio, caplog
):
    # Q8: a edição para "Tentando de novo…" falhou, então a mensagem ainda é a falha com o
    # botão. A edição igual é recusada com "message is not modified" e conta como sucesso.
    pendente = await falhar_r(bot_teste, gemini_falso)
    gemini_falso.erro = FalhaGemini()
    bot_teste.requisicao.falhar_edicoes = {TEXTO_TENTANDO_DE_NOVO}
    bot_teste.requisicao.nao_modificadas = {TEXTO_FALHA_GEMINI}

    with caplog.at_level(logging.WARNING, logger="app.handlers"):
        await bot_teste.clicar("tentar:1")

    req = bot_teste.requisicao
    assert req.edicoes == [
        edicao(TEXTO_TENTANDO_DE_NOVO),
        edicao(TEXTO_FALHA_GEMINI, teclado_esperado(1)),
    ]
    assert req.enviadas == [TEXTO_FALHA_GEMINI]  # só a do /r original
    assert pendentes_de(bot_teste) == {(CHAT_AUTORIZADO, 1): pendente}
    assert "Erro ao processar um update" not in caplog.text
    assert "Edição para a falha com botão: a mensagem já estava igual" in caplog.text

    # O botão continua valendo: com o Gemini certo e o Telegram normal, o clique registra.
    gemini_falso.erro = None
    req.falhar_edicoes = set()
    req.nao_modificadas = set()
    await bot_teste.clicar("tentar:1")
    assert req.edicoes[-1] == edicao(RESPOSTA_OK)
    assert len(banco_falso_r.refeicoes) == 1
    assert pendentes_de(bot_teste) == {}


@pytest.mark.parametrize(
    "erro, esperado",
    [
        (BadRequest("Bad Request: message is not modified: specified new message content"), True),
        (BadRequest("Message is not modified: specified new message content"), True),
        (BadRequest("message is not modified: specified new message content"), True),
        (BadRequest("Message can't be edited"), False),
        (TimedOut(), False),
        (ValueError("message is not modified"), False),
    ],
    ids=["cru-da-api", "sem-prefixo", "minusculas", "outro-bad-request", "timed-out", "outra-classe"],
)
def test_eh_mensagem_nao_modificada(erro, esperado):
    assert eh_mensagem_nao_modificada(erro) is esperado


# --- banco fora do ar e erro inesperado (P11, RN-013) ---

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "erro, esperado",
    [
        (ConnectionRefusedError("conexão recusada"), TEXTO_BANCO_FORA_DO_AR),
        (ValueError("defeito"), TEXTO_ERRO_INESPERADO),
    ],
    ids=["banco-fora", "inesperado"],
)
async def test_erro_no_clique_nao_devolve_o_pedido(
    bot_teste, gemini_falso, banco_falso_r, relogio, monkeypatch, erro, esperado
):
    await falhar_r(bot_teste, gemini_falso)

    async def falhar(*_):
        raise erro

    monkeypatch.setattr(handlers.db, "registrar_refeicao", falhar)

    await bot_teste.clicar("tentar:1")

    # A mensagem "Tentando de novo…" vira o aviso, sem botão e sem mensagem nova.
    assert bot_teste.requisicao.edicoes == [edicao(TEXTO_TENTANDO_DE_NOVO), edicao(esperado)]
    assert bot_teste.requisicao.enviadas == [TEXTO_FALHA_GEMINI]
    assert pendentes_de(bot_teste) == {}


@pytest.mark.asyncio
async def test_edicao_final_que_falha_depois_de_gravar(bot_teste, gemini_falso, banco_falso_r, relogio):
    # Aceito (Q3): a refeição foi gravada, a edição falhou e o tratar_erro avisa.
    await falhar_r(bot_teste, gemini_falso)
    bot_teste.requisicao.falhar_edicoes = {RESPOSTA_OK}

    await bot_teste.clicar("tentar:1")

    assert len(banco_falso_r.refeicoes) == 1
    assert bot_teste.requisicao.edicoes == [
        edicao(TEXTO_TENTANDO_DE_NOVO),
        edicao(RESPOSTA_OK),
        edicao(TEXTO_ERRO_INESPERADO),
    ]
    assert pendentes_de(bot_teste) == {}


# --- chamadas ao Telegram que não interrompem o clique (_sem_falhar) ---

@pytest.mark.asyncio
async def test_answer_do_dono_falhando_nao_impede_o_registro(bot_teste, gemini_falso, banco_falso_r, relogio, caplog):
    await falhar_r(bot_teste, gemini_falso)
    bot_teste.requisicao.falhar_respostas_clique = True

    with caplog.at_level(logging.WARNING, logger="app.handlers"):
        await bot_teste.clicar("tentar:1")

    assert bot_teste.requisicao.edicoes[-1] == edicao(RESPOSTA_OK)
    assert len(banco_falso_r.refeicoes) == 1
    assert "Resposta ao clique falhou: BadRequest" in caplog.text


@pytest.mark.asyncio
async def test_edicao_tentando_de_novo_falhando_nao_impede_o_registro(
    bot_teste, gemini_falso, banco_falso_r, relogio, caplog
):
    await falhar_r(bot_teste, gemini_falso)
    bot_teste.requisicao.falhar_edicoes = {TEXTO_TENTANDO_DE_NOVO}

    with caplog.at_level(logging.WARNING, logger="app.handlers"):
        await bot_teste.clicar("tentar:1")

    assert bot_teste.requisicao.edicoes == [edicao(TEXTO_TENTANDO_DE_NOVO), edicao(RESPOSTA_OK)]
    assert len(banco_falso_r.refeicoes) == 1
    assert "Edição para tentando de novo falhou: BadRequest" in caplog.text


# --- outra pessoa clica (P9) ---

@pytest.mark.asyncio
async def test_outra_pessoa_recebe_o_aviso_e_o_pedido_fica(bot_teste, gemini_falso, banco_falso_r, relogio):
    pendente = await falhar_r(bot_teste, gemini_falso)

    await bot_teste.clicar("tentar:1", usuario=(MARIA, "Maria"))

    req = bot_teste.requisicao
    assert req.respostas_clique == ["Só João pode tentar novamente."]
    assert req.respostas_clique[0] == TEXTO_SO_O_DONO.format(nome="João")
    assert req.edicoes == [] and req.botoes_removidos == []
    assert req.enviadas == [TEXTO_FALHA_GEMINI]
    assert gemini_falso.chamadas == ["arroz"]  # só a do /r
    assert pendentes_de(bot_teste) == {(CHAT_AUTORIZADO, 1): pendente}

    # Depois, o dono ainda consegue.
    await bot_teste.clicar("tentar:1")
    assert req.edicoes[-1] == edicao(RESPOSTA_OK)


@pytest.mark.asyncio
async def test_aviso_ao_nao_dono_falhando_nao_mexe_em_nada(bot_teste, gemini_falso, banco_falso_r, relogio):
    pendente = await falhar_r(bot_teste, gemini_falso)
    bot_teste.requisicao.falhar_respostas_clique = True

    await bot_teste.clicar("tentar:1", usuario=(MARIA, "Maria"))

    assert bot_teste.requisicao.edicoes == []
    assert bot_teste.requisicao.enviadas == [TEXTO_FALHA_GEMINI]  # o tratar_erro não entrou
    assert pendentes_de(bot_teste) == {(CHAT_AUTORIZADO, 1): pendente}


# --- pedido expirado ou perdido (P7) ---

@pytest.mark.asyncio
async def test_sem_pedido_avisa_e_tira_o_botao(bot_teste, gemini_falso, banco_falso_r, relogio):
    # Ex.: o bot reiniciou e perdeu os pedidos (P6).
    await bot_teste.clicar("tentar:1")

    req = bot_teste.requisicao
    assert req.respostas_clique == [TEXTO_PEDIDO_EXPIRADO]
    assert req.botoes_removidos == [(CHAT_AUTORIZADO, MENSAGEM_DO_BOT)]
    assert req.eventos == [
        ("resposta_clique", TEXTO_PEDIDO_EXPIRADO),
        ("botao_removido", MENSAGEM_DO_BOT, None),
    ]
    assert req.edicoes == []
    assert gemini_falso.chamadas == []


@pytest.mark.asyncio
@pytest.mark.parametrize("usuario", [(JOAO, "João"), (MARIA, "Maria")], ids=["dono", "outra-pessoa"])
async def test_pedido_vencido_avisa_tira_o_botao_e_sai_da_memoria(
    bot_teste, gemini_falso, banco_falso_r, relogio, usuario
):
    # Q7 da T5: vencido é expirado para qualquer um, sem o aviso de só o dono.
    await falhar_r(bot_teste, gemini_falso)
    relogio.agora = MOMENTO_PADRAO + timedelta(days=7, seconds=1)

    await bot_teste.clicar("tentar:1", usuario=usuario)

    assert bot_teste.requisicao.respostas_clique == [TEXTO_PEDIDO_EXPIRADO]
    assert bot_teste.requisicao.botoes_removidos == [(CHAT_AUTORIZADO, MENSAGEM_DO_BOT)]
    assert gemini_falso.chamadas == ["arroz"]
    assert pendentes_de(bot_teste) == {}


@pytest.mark.asyncio
async def test_expirado_com_telegram_falhando_nao_quebra(bot_teste, gemini_falso, banco_falso_r, relogio, caplog):
    bot_teste.requisicao.falhar_respostas_clique = True
    bot_teste.requisicao.falhar_remover_botao = True

    with caplog.at_level(logging.WARNING, logger="app.handlers"):
        await bot_teste.clicar("tentar:1")

    # O botão é tirado mesmo com o aviso falhando, e nada sobe para o tratar_erro.
    assert bot_teste.requisicao.botoes_removidos == [(CHAT_AUTORIZADO, MENSAGEM_DO_BOT)]
    assert bot_teste.requisicao.edicoes == []
    assert bot_teste.requisicao.enviadas == []
    assert "Aviso de pedido expirado falhou: BadRequest" in caplog.text
    assert "Remoção do botão falhou: BadRequest" in caplog.text
    assert "Erro ao processar um update" not in caplog.text


# --- duplo clique (P10) ---

@pytest.mark.asyncio
async def test_duplo_clique_registra_uma_vez(bot_teste, gemini_falso, banco_falso_r, relogio):
    await falhar_r(bot_teste, gemini_falso)

    await bot_teste.clicar("tentar:1")
    await bot_teste.clicar("tentar:1")

    assert len(banco_falso_r.refeicoes) == 1
    assert gemini_falso.chamadas == ["arroz", "arroz"]
    assert bot_teste.requisicao.respostas_clique == [None, TEXTO_PEDIDO_EXPIRADO]


@pytest.mark.asyncio
async def test_pedido_sai_da_memoria_antes_de_qualquer_pausa(
    bot_teste, gemini_falso, banco_falso_r, relogio, monkeypatch
):
    # Sem contar com a fila (D-047): um segundo clique enquanto o primeiro ainda espera o
    # Gemini já não encontra o pedido.
    await falhar_r(bot_teste, gemini_falso)
    chamou = asyncio.Event()
    liberar = asyncio.Event()

    async def estimar_lento(cliente, modelo, texto):
        chamou.set()
        await liberar.wait()
        return RespostaGemini(itens=[criar_item()], ignorados=[])

    monkeypatch.setattr(handlers.gemini, "estimar", estimar_lento)

    async with asyncio.timeout(5):
        primeiro = asyncio.create_task(bot_teste.clicar("tentar:1"))
        await chamou.wait()
        await bot_teste.clicar("tentar:1")
        assert bot_teste.requisicao.respostas_clique == [None, TEXTO_PEDIDO_EXPIRADO]
        liberar.set()
        await primeiro

    assert len(banco_falso_r.refeicoes) == 1
    assert bot_teste.requisicao.edicoes[-1] == edicao(RESPOSTA_OK)


# --- filtro de chats (RN-002) e callback_data ---

@pytest.mark.asyncio
async def test_clique_em_chat_nao_autorizado_e_ignorado(bot_teste, gemini_falso, banco_falso_r, relogio):
    pendente = {
        "telegram_id": JOAO,
        "nome": "João",
        "descricao": "arroz",
        "texto_limpo": "arroz",
        "momento": MOMENTO_PADRAO,
    }
    bot_teste.app.bot_data["pendentes"] = {(CHAT_NAO_AUTORIZADO, 1): pendente}

    await bot_teste.clicar("tentar:1", chat_id=CHAT_NAO_AUTORIZADO)

    # Barrado pelo filtrar_chats, sem answer (aceito, Q4).
    assert bot_teste.requisicao.eventos == []
    assert gemini_falso.chamadas == []
    assert bot_teste.app.bot_data["pendentes"] == {(CHAT_NAO_AUTORIZADO, 1): pendente}


@pytest.mark.asyncio
@pytest.mark.parametrize("dados", ["tentar:", "tentar:abc", "tentar:1:2"])
async def test_callback_malformado_so_responde(bot_teste, gemini_falso, banco_falso_r, relogio, caplog, dados):
    pendente = await falhar_r(bot_teste, gemini_falso)

    with caplog.at_level(logging.WARNING, logger="app.handlers"):
        await bot_teste.clicar(dados)

    req = bot_teste.requisicao
    assert req.respostas_clique == [None]
    assert req.edicoes == [] and req.botoes_removidos == []
    assert gemini_falso.chamadas == ["arroz"]
    assert pendentes_de(bot_teste) == {(CHAT_AUTORIZADO, 1): pendente}
    assert "Clique com callback_data inválido" in caplog.text


@pytest.mark.asyncio
async def test_callback_malformado_com_answer_falhando_nao_quebra(bot_teste, relogio):
    bot_teste.requisicao.falhar_respostas_clique = True
    await bot_teste.clicar("tentar:abc")
    assert bot_teste.requisicao.enviadas == [] and bot_teste.requisicao.edicoes == []


@pytest.mark.asyncio
async def test_callback_de_outro_botao_nao_chega_aqui(bot_teste, gemini_falso, relogio):
    await bot_teste.clicar("apagar:1")
    assert bot_teste.requisicao.eventos == []


# --- tratar_erro num clique ---

def update_de_clique(bot_teste, dados: str, acessivel: bool) -> Update:
    mensagem = {"message_id": MENSAGEM_DO_BOT, "chat": {"id": CHAT_AUTORIZADO, "type": "group"}, "date": 0}
    if acessivel:
        mensagem |= {"date": 1, "text": TEXTO_FALHA_GEMINI}
    return Update.de_json(
        {
            "update_id": 99,
            "callback_query": {
                "id": "99",
                "from": {"id": JOAO, "is_bot": False, "first_name": "João"},
                "chat_instance": "1",
                "data": dados,
                "message": mensagem,
            },
        },
        bot_teste.app.bot,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("acessivel", [True, False], ids=["acessivel", "inacessivel"])
async def test_tratar_erro_edita_a_mensagem_do_clique_sem_aviso_do_ptb(bot_teste, recwarn, acessivel):
    update = update_de_clique(bot_teste, "tentar:1", acessivel)
    context = SimpleNamespace(error=ConnectionRefusedError(), bot=bot_teste.app.bot)

    await handlers.tratar_erro(update, context)

    assert bot_teste.requisicao.edicoes == [edicao(TEXTO_BANCO_FORA_DO_AR)]
    assert bot_teste.requisicao.enviadas == []
    # Não passou pelo effective_message, que avisaria com uma InaccessibleMessage.
    assert not [aviso for aviso in recwarn if "effective_message" in str(aviso.message)]


@pytest.mark.asyncio
async def test_tratar_erro_em_outro_botao_responde_como_antes(bot_teste):
    update = update_de_clique(bot_teste, "apagar:1", acessivel=True)
    context = SimpleNamespace(error=ValueError("x"), bot=bot_teste.app.bot)

    await handlers.tratar_erro(update, context)

    assert bot_teste.requisicao.edicoes == []
    assert bot_teste.requisicao.enviadas == [TEXTO_ERRO_INESPERADO]


@pytest.mark.asyncio
async def test_tratar_erro_com_edicao_falhando_so_registra(bot_teste, caplog):
    bot_teste.requisicao.falhar_edicoes = {TEXTO_ERRO_INESPERADO}
    update = update_de_clique(bot_teste, "tentar:1", acessivel=True)
    context = SimpleNamespace(error=ValueError("x"), bot=bot_teste.app.bot)

    await handlers.tratar_erro(update, context)

    assert "Não consegui avisar a pessoa sobre o erro" in caplog.text
