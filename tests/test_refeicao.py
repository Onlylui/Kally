"""/r sem Postgres: tratamento do texto, cálculo, respostas, silêncio e erros de banco."""

import logging
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import asyncpg
import pytest
from telegram import Message, Update
from telegram.error import NetworkError
from telegram.ext import CallbackContext, MessageHandler

from app import handlers
from app.gemini import FalhaGemini, ItemEstimado, RespostaGemini
from app.handlers import (
    LIMITE_DESCRICAO,
    TEXTO_BANCO_FORA_DO_AR,
    TEXTO_ERRO_INESPERADO,
    ROTULO_TENTAR,
    TEXTO_FALHA_GEMINI,
    TEXTO_PEDIDO_EXPIRADO,
    TEXTO_R_MUITO_LONGO,
    TEXTO_R_NENHUM_ALIMENTO,
    TEXTO_R_SEM_DESCRICAO,
    TEXTO_SO_O_DONO,
    TEXTO_TENTANDO_DE_NOVO,
    alimentos_para_salvar,
    calcular_itens,
    eh_erro_de_banco,
    extrair_descricao,
    formatar_gramas,
    formatar_kcal,
    limpar_descricao,
    resposta_refeicao,
)
from tests.conftest import CHAT_AUTORIZADO, CHAT_NAO_AUTORIZADO, JOAO, MARIA


def criar_item(nome="arroz", gramas=150, kcal_100g=130, **campos) -> ItemEstimado:
    valores = {
        "nome": nome,
        "texto": f"{gramas} g de {nome}",
        "gramas": gramas,
        "kcal_100g": kcal_100g,
        "proteina_100g": 2.5,
        "carbo_100g": 28,
        "gordura_100g": 0.3,
        "porcao_g": 45,
        "porcao_nome": "1 colher de servir",
        "alcoolico": False,
    }
    return ItemEstimado(**(valores | campos))


def linha_base(id=1, kcal="130", proteina="2.5", carbo="28", gordura="0.3") -> dict:
    return {
        "id": id,
        "kcal_100g": Decimal(kcal),
        "proteina_100g": Decimal(proteina),
        "carbo_100g": Decimal(carbo),
        "gordura_100g": Decimal(gordura),
    }


# --- extrair_descricao ---

@pytest.mark.parametrize(
    "texto, esperado",
    [
        ("/r arroz", "arroz"),
        ("/r@KallyBot arroz e feijão", "arroz e feijão"),
        ("/R arroz", "arroz"),
        ("/r", ""),
        ("/r   ", ""),
        ("/r\narroz\nfeijão", "arroz\nfeijão"),
        ("/r arroz\n\n  feijão   e  ovo", "arroz\n\n  feijão   e  ovo"),
    ],
)
def test_extrair_descricao(texto, esperado):
    assert extrair_descricao(texto) == esperado


# --- limpar_descricao (D8) ---

@pytest.mark.parametrize(
    "texto, esperado",
    [
        ("arroz", "arroz"),
        ("arroz   e    feijão", "arroz e feijão"),
        ("  arroz  ", "arroz"),
        ("arroz\nfeijão", "arroz\nfeijão"),
        ("arroz\n\n\n  feijão  \n", "arroz\nfeijão"),
        ("arroz\r\nfeijão", "arroz\nfeijão"),
        ("arroz\t\tfeijão", "arroz feijão"),
        ("", ""),
        ("   \n  \n ", ""),
    ],
)
def test_limpar_descricao(texto, esperado):
    assert limpar_descricao(texto) == esperado


# --- cálculo (P2, P4) ---

def test_alimentos_para_salvar_normaliza_o_nome():
    linha = alimentos_para_salvar([criar_item(nome=" Feijão ", kcal_100g=130.1, porcao_nome=" 1 concha ")])[0]
    assert linha["nome"] == "feijao"
    assert linha["kcal_100g"] == Decimal("130.1")
    assert linha["porcao_nome"] == "1 concha"


def test_calcular_item():
    item = calcular_itens([criar_item(gramas=150)], {"arroz": linha_base(id=7)})[0]
    assert item["alimento_id"] == 7
    assert item["gramas"] == Decimal("150")
    assert item["kcal"] == Decimal("195")
    assert item["proteina_g"] == Decimal("3.8")  # 3,75
    assert item["carbo_g"] == Decimal("42.0")
    assert item["gordura_g"] == Decimal("0.5")  # 0,45


@pytest.mark.parametrize(
    "gramas, kcal_100g, esperado",
    [
        (100, "100.5", 101),  # ROUND_HALF_UP, não arredondamento bancário
        (100, "101.5", 102),
        (100, "100.4", 100),
        (50, "1", 1),  # 0,5
        (1, "1", 0),
    ],
)
def test_kcal_arredonda_para_inteiro(gramas, kcal_100g, esperado):
    item = calcular_itens([criar_item(gramas=gramas)], {"arroz": linha_base(kcal=kcal_100g)})[0]
    assert item["kcal"] == esperado


def test_calculo_usa_os_valores_da_base_e_os_gramas_do_gemini():
    # A base diz 100 kcal; o Gemini disse 130 agora. A base vence (P2).
    item = calcular_itens([criar_item(gramas=200, kcal_100g=130)], {"arroz": linha_base(kcal="100")})[0]
    assert item["kcal"] == 200


def test_calculo_acha_a_base_pelo_nome_normalizado():
    item = calcular_itens([criar_item(nome="Feijão")], {"feijao": linha_base(id=3)})[0]
    assert item["alimento_id"] == 3
    assert item["nome"] == "Feijão"  # P10: a resposta usa o nome como veio


# --- formatação ---

@pytest.mark.parametrize("kcal, esperado", [(0, "0"), (90, "90"), (999, "999"), (1420, "1.420"), (1234567, "1.234.567")])
def test_formatar_kcal(kcal, esperado):
    assert formatar_kcal(kcal) == esperado


@pytest.mark.parametrize(
    "gramas, esperado",
    [("150", "150"), ("150.0", "150"), ("62.5", "62,5"), ("33.333", "33,3"), ("100.04", "100")],
)
def test_formatar_gramas(gramas, esperado):
    assert formatar_gramas(Decimal(gramas)) == esperado


ITENS = [
    {"nome": "arroz", "gramas": Decimal("200"), "kcal": Decimal("260")},
    {"nome": "feijão", "gramas": Decimal("100"), "kcal": Decimal("75")},
]
HOJE = date(2026, 11, 1)


def test_resposta_hoje():
    assert resposta_refeicao("João", ITENS, 1420, HOJE, HOJE, []) == (
        "João: +335 kcal · total hoje: 1.420 kcal\n"
        "arroz 200 g · 260 kcal · feijão 100 g · 75 kcal"
    )


def test_resposta_de_ontem_enviada_depois_da_meia_noite():
    assert resposta_refeicao("João", ITENS, 2130, date(2026, 10, 31), HOJE, []) == (
        "João: +335 kcal · total de 31/10: 2.130 kcal\n"
        "arroz 200 g · 260 kcal · feijão 100 g · 75 kcal"
    )


def test_resposta_com_ignorados():
    assert resposta_refeicao("João", ITENS[:1], 260, HOJE, HOJE, ["kkkk", " ", "asdf"]) == (
        "João: +260 kcal · total hoje: 260 kcal\n"
        "arroz 200 g · 260 kcal\n"
        "Ignorei: kkkk, asdf"
    )


def test_resposta_sem_botoes_e_sem_unidades():
    texto = resposta_refeicao("João", ITENS, 335, HOJE, HOJE, [])
    assert "un.)" not in texto
    assert "Corrigir" not in texto


def test_textos_do_r():
    assert TEXTO_R_SEM_DESCRICAO == "Descreva o que comeu, ex.: /r 150 g de arroz e 1 filé de frango"
    assert TEXTO_R_MUITO_LONGO == "Descrição muito longa. Use até 500 caracteres."
    assert TEXTO_R_NENHUM_ALIMENTO == (
        "Não identifiquei nenhum alimento. Descreva o que comeu, ex.: /r 150 g de arroz e 1 filé de frango"
    )
    assert TEXTO_FALHA_GEMINI == "Não consegui estimar agora. Nada foi registrado."
    assert TEXTO_BANCO_FORA_DO_AR == "Não consegui confirmar o registro agora. Tente de novo em instantes."
    assert TEXTO_ERRO_INESPERADO == "Algo deu errado. Tente de novo em instantes."


def test_textos_da_etapa_4():
    # Iguais ao exemplos.md, seção "O Gemini falha" (RN-017). "…" é um caractere só (U+2026).
    assert TEXTO_TENTANDO_DE_NOVO == "Tentando de novo…"
    assert TEXTO_PEDIDO_EXPIRADO == "Esse pedido expirou. Mande o /r de novo."
    assert TEXTO_SO_O_DONO.format(nome="João") == "Só João pode tentar de novo."
    assert ROTULO_TENTAR == "\U0001F504 Tentar de novo"


# --- handlers registrados ---

def todos_os_handlers(app) -> list:
    return [handler for grupo in app.handlers.values() for handler in grupo]


@pytest.mark.asyncio
async def test_nao_ha_handler_de_mensagem_sem_comando(bot_teste):
    assert not any(isinstance(handler, MessageHandler) for handler in todos_os_handlers(bot_teste.app))


def test_papagaio_nao_existe_mais():
    assert not hasattr(handlers, "ecoar")


# --- comando_r com banco falso ---

@pytest.fixture
def banco_falso(monkeypatch):
    chamadas = SimpleNamespace(usuarios=[], alimentos=[], refeicoes=[])

    async def salvar_usuario(pool, telegram_id, nome):
        chamadas.usuarios.append((telegram_id, nome))

    async def salvar_alimentos(pool, alimentos):
        chamadas.alimentos.append(alimentos)
        return {a["nome"]: linha_base(id=i, kcal=str(a["kcal_100g"])) for i, a in enumerate(alimentos, 1)}

    async def registrar_refeicao(pool, *argumentos):
        chamadas.refeicoes.append(argumentos)
        return 1420

    monkeypatch.setattr(handlers.db, "salvar_usuario", salvar_usuario)
    monkeypatch.setattr(handlers.db, "salvar_alimentos", salvar_alimentos)
    monkeypatch.setattr(handlers.db, "registrar_refeicao", registrar_refeicao)
    return chamadas


@pytest.mark.asyncio
async def test_r_registra_e_responde(bot_teste, gemini_falso, banco_falso):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item(gramas=200)], ignorados=[])

    # 02:30 UTC de segunda ainda é domingo em São Paulo (RN-001, RN-007).
    momento = datetime(2026, 11, 2, 2, 30, tzinfo=timezone.utc)
    respostas = await bot_teste.enviar("/r 200 g de arroz", momento=momento)

    assert gemini_falso.chamadas == ["200 g de arroz"]
    assert banco_falso.usuarios == [(JOAO, "João")]
    telegram_id, chat_id, descricao, kcal, _, _, _, data, hora, itens = banco_falso.refeicoes[0]
    assert (telegram_id, chat_id, descricao, kcal) == (JOAO, CHAT_AUTORIZADO, "200 g de arroz", 260)
    assert (data, hora) == (date(2026, 11, 1), time(23, 30))
    assert len(itens) == 1
    assert len(respostas) == 1
    assert respostas[0].startswith("João: +260 kcal · total de 01/11: 1.420 kcal\narroz 200 g · 260 kcal")


@pytest.mark.asyncio
async def test_r_limpa_o_texto_para_o_gemini_e_guarda_o_original(bot_teste, gemini_falso, banco_falso):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item()], ignorados=[])
    await bot_teste.enviar("/r  arroz   e  feijão\n\n  2  ovos  ")

    assert gemini_falso.chamadas == ["arroz e feijão\n2 ovos"]
    assert banco_falso.refeicoes[0][2] == "arroz   e  feijão\n\n  2  ovos  "


@pytest.mark.asyncio
async def test_r_com_ignorados_registra_e_avisa(bot_teste, gemini_falso, banco_falso):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item()], ignorados=["kkkk"])
    respostas = await bot_teste.enviar("/r arroz kkkk")
    assert len(banco_falso.refeicoes) == 1
    assert respostas[0].endswith("\nIgnorei: kkkk")


@pytest.mark.asyncio
@pytest.mark.parametrize("texto", ["/r", "/r    ", "/r\n\n  \n", "/r@KallyBot"])
async def test_r_vazio_nao_chama_o_gemini(bot_teste, gemini_falso, banco_falso, texto):
    assert await bot_teste.enviar(texto) == [TEXTO_R_SEM_DESCRICAO]
    assert gemini_falso.chamadas == []
    assert banco_falso.alimentos == banco_falso.refeicoes == []


@pytest.mark.asyncio
async def test_r_longo_demais_nao_chama_o_gemini(bot_teste, gemini_falso, banco_falso):
    assert await bot_teste.enviar("/r " + "a" * (LIMITE_DESCRICAO + 1)) == [TEXTO_R_MUITO_LONGO]
    assert gemini_falso.chamadas == []
    assert banco_falso.alimentos == banco_falso.refeicoes == []


@pytest.mark.asyncio
async def test_limite_vale_para_o_texto_limpo(bot_teste, gemini_falso, banco_falso):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item()], ignorados=[])
    # 500 caracteres depois da limpeza, bem mais antes dela.
    texto = "a" * 250 + " " * 300 + "b" * 249
    await bot_teste.enviar("/r " + texto)
    assert len(gemini_falso.chamadas) == 1
    assert len(gemini_falso.chamadas[0]) == LIMITE_DESCRICAO


@pytest.mark.asyncio
async def test_r_sem_alimento_nao_grava(bot_teste, gemini_falso, banco_falso):
    gemini_falso.resposta = RespostaGemini(itens=[], ignorados=["kkkkk"])
    assert await bot_teste.enviar("/r kkkkk") == [TEXTO_R_NENHUM_ALIMENTO]
    assert len(gemini_falso.chamadas) == 1
    assert banco_falso.alimentos == banco_falso.refeicoes == []
    assert bot_teste.requisicao.eventos == [
        ("acao", CHAT_AUTORIZADO, "typing"),
        ("gemini", "kkkkk"),
        ("mensagem", TEXTO_R_NENHUM_ALIMENTO),
    ]


@pytest.mark.asyncio
async def test_falha_do_gemini_nao_grava(bot_teste, gemini_falso, banco_falso):
    gemini_falso.erro = FalhaGemini()
    assert await bot_teste.enviar("/r arroz") == [TEXTO_FALHA_GEMINI]
    assert len(gemini_falso.chamadas) == 1
    assert banco_falso.alimentos == banco_falso.refeicoes == []
    assert bot_teste.requisicao.eventos == [
        ("acao", CHAT_AUTORIZADO, "typing"),
        ("gemini", "arroz"),
        ("mensagem", TEXTO_FALHA_GEMINI),
    ]


# --- botão "Tentar de novo" e pedido guardado (RN-017, P5, P6) ---

def teclado_esperado(message_id: int) -> dict:
    return {"inline_keyboard": [[{"text": ROTULO_TENTAR, "callback_data": f"tentar:{message_id}"}]]}


def pendentes_de(bot_teste) -> dict:
    return bot_teste.app.bot_data.get("pendentes", {})


@pytest.mark.asyncio
async def test_falha_do_gemini_mostra_o_botao_e_guarda_o_pedido(bot_teste, gemini_falso, banco_falso):
    gemini_falso.erro = FalhaGemini()
    momento = datetime(2026, 11, 1, 15, 0, tzinfo=timezone.utc)

    respostas = await bot_teste.enviar("/r  arroz   e feijão ", momento=momento)

    assert respostas == [TEXTO_FALHA_GEMINI]
    # O primeiro update do bot_teste tem message_id 1.
    assert bot_teste.requisicao.teclados == [teclado_esperado(1)]
    assert pendentes_de(bot_teste) == {
        (CHAT_AUTORIZADO, 1): {
            "telegram_id": JOAO,
            "nome": "João",
            "descricao": "arroz   e feijão ",  # como a pessoa escreveu, com os espaços
            "texto_limpo": "arroz e feijão",
            "momento": momento,
        }
    }
    assert pendentes_de(bot_teste)[(CHAT_AUTORIZADO, 1)]["momento"].utcoffset() == timedelta(0)


@pytest.mark.asyncio
async def test_duas_falhas_guardam_dois_pedidos(bot_teste, gemini_falso, banco_falso):
    gemini_falso.erro = FalhaGemini()
    await bot_teste.enviar("/r arroz")
    await bot_teste.enviar("/r feijão", usuario=(MARIA, "Maria"))

    assert bot_teste.requisicao.teclados == [teclado_esperado(1), teclado_esperado(2)]
    pendentes = pendentes_de(bot_teste)
    assert set(pendentes) == {(CHAT_AUTORIZADO, 1), (CHAT_AUTORIZADO, 2)}
    assert pendentes[(CHAT_AUTORIZADO, 1)]["telegram_id"] == JOAO
    assert pendentes[(CHAT_AUTORIZADO, 2)]["telegram_id"] == MARIA
    assert pendentes[(CHAT_AUTORIZADO, 2)]["nome"] == "Maria"


@pytest.mark.asyncio
async def test_pedido_e_guardado_antes_da_resposta(bot_teste, gemini_falso, banco_falso):
    # Mesmo que a resposta não chegue ao Telegram, o pedido já está guardado.
    gemini_falso.erro = FalhaGemini()
    bot_teste.requisicao.falhar_mensagens = True

    await bot_teste.enviar("/r arroz")

    assert set(pendentes_de(bot_teste)) == {(CHAT_AUTORIZADO, 1)}


def _r_vazio(gemini_falso, monkeypatch):
    return "/r   "


def _r_longo(gemini_falso, monkeypatch):
    return "/r " + "a" * (LIMITE_DESCRICAO + 1)


def _r_sem_alimento(gemini_falso, monkeypatch):
    gemini_falso.resposta = RespostaGemini(itens=[], ignorados=["kkkkk"])
    return "/r kkkkk"


def _r_com_erro(funcao, erro):
    def preparar(gemini_falso, monkeypatch):
        gemini_falso.resposta = RespostaGemini(itens=[criar_item()], ignorados=[])

        async def falhar(*_):
            raise erro

        monkeypatch.setattr(handlers.db, funcao, falhar)
        return "/r arroz"

    return preparar


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "preparar, esperado",
    [
        (_r_vazio, TEXTO_R_SEM_DESCRICAO),
        (_r_longo, TEXTO_R_MUITO_LONGO),
        (_r_sem_alimento, TEXTO_R_NENHUM_ALIMENTO),
        (_r_com_erro("salvar_usuario", ConnectionRefusedError()), TEXTO_BANCO_FORA_DO_AR),
        (_r_com_erro("salvar_alimentos", ConnectionRefusedError()), TEXTO_BANCO_FORA_DO_AR),
        (_r_com_erro("registrar_refeicao", ConnectionRefusedError()), TEXTO_BANCO_FORA_DO_AR),
        (_r_com_erro("registrar_refeicao", ValueError("defeito")), TEXTO_ERRO_INESPERADO),
    ],
    ids=["vazio", "longo", "nenhum-alimento", "banco-usuario", "banco-alimentos", "banco-refeicao", "inesperado"],
)
async def test_sem_botao_e_sem_pedido_fora_da_falha_do_gemini(
    bot_teste, gemini_falso, banco_falso, monkeypatch, preparar, esperado
):
    # P5: o botão só aparece na falha do Gemini.
    assert await bot_teste.enviar(preparar(gemini_falso, monkeypatch)) == [esperado]
    assert bot_teste.requisicao.teclados == [None]
    assert pendentes_de(bot_teste) == {}


@pytest.mark.asyncio
async def test_sucesso_sem_botao(bot_teste, gemini_falso, banco_falso):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item()], ignorados=[])
    await bot_teste.enviar("/r arroz")
    assert bot_teste.requisicao.teclados == [None]
    assert pendentes_de(bot_teste) == {}


@pytest.mark.asyncio
async def test_chat_nao_autorizado_nao_guarda_pedido(bot_teste, gemini_falso, banco_falso):
    gemini_falso.erro = FalhaGemini()
    assert await bot_teste.enviar("/r arroz", chat_id=CHAT_NAO_AUTORIZADO) == []
    assert gemini_falso.chamadas == []
    assert pendentes_de(bot_teste) == {}


# --- "digitando…" (RN-017 / D-049) ---

def eventos_de_acao(bot_teste) -> list[tuple]:
    return [evento for evento in bot_teste.requisicao.eventos if evento[0] == "acao"]


@pytest.mark.asyncio
async def test_r_manda_digitando_no_chat_certo_antes_do_gemini(bot_teste, gemini_falso, banco_falso):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item(gramas=200)], ignorados=[])
    respostas = await bot_teste.enviar("/r 200 g de arroz")

    assert bot_teste.requisicao.eventos == [
        ("acao", CHAT_AUTORIZADO, "typing"),
        ("gemini", "200 g de arroz"),
        ("mensagem", respostas[0]),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("texto", ["/r", "/r   ", "/r " + "a" * (LIMITE_DESCRICAO + 1)])
async def test_r_vazio_e_longo_nao_mandam_digitando(bot_teste, gemini_falso, banco_falso, texto):
    await bot_teste.enviar(texto)
    assert eventos_de_acao(bot_teste) == []


@pytest.mark.asyncio
async def test_falha_no_digitando_nao_impede_o_registro(bot_teste, gemini_falso, banco_falso, caplog):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item(gramas=200)], ignorados=[])
    bot_teste.requisicao.falhar_acoes = True

    with caplog.at_level(logging.WARNING, logger="app.handlers"):
        respostas = await bot_teste.enviar("/r 200 g de arroz")

    assert len(banco_falso.refeicoes) == 1
    assert len(respostas) == 1
    assert respostas[0].startswith("João: +260 kcal")
    assert eventos_de_acao(bot_teste) == [("acao", CHAT_AUTORIZADO, "typing")]
    assert "Aviso de digitando falhou: BadRequest" in caplog.text


# O mecanismo do "digitando…" é testado em tests/test_digitando.py. Aqui, com um
# `digitando` falso, confere-se que o /r inteiro (Gemini e banco) roda dentro dele (D-049).

@pytest.fixture
def digitando_falso(monkeypatch, bot_teste):
    """Troca o handlers.digitando: registra ("entrou", chat_id) e ("saiu", chat_id) nos eventos."""
    eventos = bot_teste.requisicao.eventos

    @asynccontextmanager
    async def digitando(bot, chat_id):
        eventos.append(("entrou", chat_id))
        try:
            yield
        finally:
            eventos.append(("saiu", chat_id))

    monkeypatch.setattr(handlers, "digitando", digitando)


@pytest.mark.asyncio
async def test_r_grava_dentro_do_digitando(bot_teste, gemini_falso, banco_falso, digitando_falso, monkeypatch):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item(gramas=200)], ignorados=[])
    registrar_original = handlers.db.registrar_refeicao

    async def registrar(pool, *argumentos):
        bot_teste.requisicao.eventos.append(("banco",))
        return await registrar_original(pool, *argumentos)

    monkeypatch.setattr(handlers.db, "registrar_refeicao", registrar)
    respostas = await bot_teste.enviar("/r 200 g de arroz")

    assert bot_teste.requisicao.eventos == [
        ("entrou", CHAT_AUTORIZADO),
        ("gemini", "200 g de arroz"),
        ("banco",),
        ("saiu", CHAT_AUTORIZADO),
        ("mensagem", respostas[0]),
    ]


@pytest.mark.asyncio
async def test_digitando_para_na_falha_do_gemini(bot_teste, gemini_falso, banco_falso, digitando_falso):
    gemini_falso.erro = FalhaGemini()
    await bot_teste.enviar("/r arroz")

    assert bot_teste.requisicao.eventos == [
        ("entrou", CHAT_AUTORIZADO),
        ("gemini", "arroz"),
        ("saiu", CHAT_AUTORIZADO),
        ("mensagem", TEXTO_FALHA_GEMINI),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("funcao", ["salvar_alimentos", "registrar_refeicao"])
async def test_digitando_para_no_erro_de_banco(
    bot_teste, gemini_falso, banco_falso, digitando_falso, monkeypatch, funcao
):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item()], ignorados=[])

    async def falhar(*_):
        raise ConnectionRefusedError("conexão recusada")

    monkeypatch.setattr(handlers.db, funcao, falhar)
    await bot_teste.enviar("/r arroz")

    assert bot_teste.requisicao.eventos == [
        ("entrou", CHAT_AUTORIZADO),
        ("gemini", "arroz"),
        ("saiu", CHAT_AUTORIZADO),
        ("mensagem", TEXTO_BANCO_FORA_DO_AR),
    ]


# --- processar_refeicao chamada direto (P8) ---

def contexto_de(bot_teste) -> CallbackContext:
    return CallbackContext(bot_teste.app)


@pytest.mark.asyncio
async def test_processar_refeicao_usa_o_momento_recebido(bot_teste, gemini_falso, banco_falso):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item(gramas=200)], ignorados=[])

    # 02:30 UTC de segunda ainda é domingo 23:30 em São Paulo (RN-001, RN-007).
    momento = datetime(2026, 11, 2, 2, 30, tzinfo=timezone.utc)
    texto = await handlers.processar_refeicao(
        contexto_de(bot_teste), CHAT_AUTORIZADO, JOAO, "João", "200 g de arroz", "200 g de arroz", momento
    )

    telegram_id, chat_id, descricao, _, _, _, _, data, hora, _ = banco_falso.refeicoes[0]
    assert (telegram_id, chat_id, descricao) == (JOAO, CHAT_AUTORIZADO, "200 g de arroz")
    assert (data, hora) == (date(2026, 11, 1), time(23, 30))
    assert texto.startswith("João: +260 kcal · total de 01/11: 1.420 kcal")
    assert banco_falso.usuarios == []  # quem chama é que salva o usuário


@pytest.mark.asyncio
async def test_processar_refeicao_deixa_falha_gemini_subir(bot_teste, gemini_falso, banco_falso):
    gemini_falso.erro = FalhaGemini()
    momento = datetime(2026, 11, 1, 15, 0, tzinfo=timezone.utc)

    with pytest.raises(FalhaGemini):
        await handlers.processar_refeicao(
            contexto_de(bot_teste), CHAT_AUTORIZADO, JOAO, "João", "arroz", "arroz", momento
        )

    assert banco_falso.alimentos == banco_falso.refeicoes == []
    assert bot_teste.requisicao.enviadas == []


@pytest.mark.asyncio
async def test_processar_refeicao_sem_alimento_devolve_o_texto(bot_teste, gemini_falso, banco_falso):
    gemini_falso.resposta = RespostaGemini(itens=[], ignorados=["kkkkk"])
    momento = datetime(2026, 11, 1, 15, 0, tzinfo=timezone.utc)

    texto = await handlers.processar_refeicao(
        contexto_de(bot_teste), CHAT_AUTORIZADO, JOAO, "João", "kkkkk", "kkkkk", momento
    )

    assert texto == TEXTO_R_NENHUM_ALIMENTO
    assert banco_falso.alimentos == banco_falso.refeicoes == []
    assert bot_teste.requisicao.enviadas == []


# --- filtro e silêncio ---

@pytest.mark.asyncio
async def test_r_em_chat_nao_autorizado_nao_chama_o_gemini(bot_teste, gemini_falso, banco_falso):
    assert await bot_teste.enviar("/r arroz", chat_id=CHAT_NAO_AUTORIZADO) == []
    assert gemini_falso.chamadas == []
    assert banco_falso.usuarios == []
    assert eventos_de_acao(bot_teste) == []  # RN-002: barrado antes do "digitando…"


@pytest.mark.asyncio
async def test_mensagem_sem_comando_recebe_silencio(bot_teste, gemini_falso, banco_falso):
    assert await bot_teste.enviar("almocei arroz, feijão e bife") == []
    assert gemini_falso.chamadas == []
    assert banco_falso.usuarios == []


@pytest.mark.asyncio
async def test_id_continua_funcionando(bot_teste):
    assert await bot_teste.enviar("/id") == [f"ID deste chat: {CHAT_AUTORIZADO}"]
    assert await bot_teste.enviar("/id", chat_id=CHAT_NAO_AUTORIZADO) == [f"ID deste chat: {CHAT_NAO_AUTORIZADO}"]


# --- banco fora do ar ---

@pytest.mark.parametrize(
    "erro",
    [
        OSError("conexão recusada"),
        ConnectionRefusedError(),
        TimeoutError(),
        asyncpg.PostgresConnectionError("caiu"),
        asyncpg.InterfaceError("pool fechado"),
        asyncpg.CheckViolationError("check"),
    ],
)
def test_eh_erro_de_banco(erro):
    assert eh_erro_de_banco(erro)


@pytest.mark.parametrize("erro", [ValueError("x"), KeyError("x"), RuntimeError("x"), None])
def test_nao_eh_erro_de_banco(erro):
    assert not eh_erro_de_banco(erro)


@pytest.mark.asyncio
@pytest.mark.parametrize("funcao", ["salvar_usuario", "salvar_alimentos", "registrar_refeicao"])
async def test_banco_fora_do_ar_no_r(bot_teste, gemini_falso, banco_falso, monkeypatch, funcao):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item()], ignorados=[])

    async def falhar(*_):
        raise ConnectionRefusedError("conexão recusada")

    monkeypatch.setattr(handlers.db, funcao, falhar)
    assert await bot_teste.enviar("/r arroz") == [TEXTO_BANCO_FORA_DO_AR]


@pytest.mark.asyncio
async def test_banco_fora_do_ar_antes_do_gemini_nao_gasta_a_chamada(bot_teste, gemini_falso, monkeypatch):
    async def falhar(*_):
        raise OSError("conexão recusada")

    monkeypatch.setattr(handlers.db, "salvar_usuario", falhar)
    await bot_teste.enviar("/r arroz")
    assert gemini_falso.chamadas == []


@pytest.mark.asyncio
@pytest.mark.parametrize("texto", ["/peso", "/peso 82,4"])
async def test_banco_fora_do_ar_no_peso(bot_teste, monkeypatch, texto):
    async def falhar(*_):
        raise asyncpg.PostgresConnectionError("caiu")

    monkeypatch.setattr(handlers.db, "salvar_usuario", falhar)
    assert await bot_teste.enviar(texto) == [TEXTO_BANCO_FORA_DO_AR]


@pytest.mark.asyncio
async def test_erro_que_nao_e_de_banco_nao_responde_o_texto_do_banco(bot_teste, monkeypatch):
    async def falhar(*_):
        raise ValueError("defeito no código")

    monkeypatch.setattr(handlers.db, "salvar_usuario", falhar)
    respostas = await bot_teste.enviar("/peso")
    assert respostas == [TEXTO_ERRO_INESPERADO]
    assert TEXTO_BANCO_FORA_DO_AR not in respostas


@pytest.mark.asyncio
async def test_erro_inesperado_no_peso_ao_registrar(bot_teste, banco_falso, monkeypatch):
    async def falhar(*_):
        raise KeyError("defeito no código")

    monkeypatch.setattr(handlers.db, "registrar_peso", falhar)
    assert await bot_teste.enviar("/peso 82,4") == [TEXTO_ERRO_INESPERADO]


@pytest.mark.asyncio
@pytest.mark.parametrize("funcao", ["salvar_usuario", "salvar_alimentos", "registrar_refeicao"])
async def test_erro_inesperado_no_r(bot_teste, gemini_falso, banco_falso, monkeypatch, funcao):
    gemini_falso.resposta = RespostaGemini(itens=[criar_item()], ignorados=[])

    async def falhar(*_):
        raise ValueError("defeito no código")

    monkeypatch.setattr(handlers.db, funcao, falhar)
    assert await bot_teste.enviar("/r arroz") == [TEXTO_ERRO_INESPERADO]


@pytest.mark.asyncio
async def test_erro_inesperado_vai_para_o_log(bot_teste, monkeypatch, caplog):
    async def falhar(*_):
        raise ValueError("defeito no código")

    monkeypatch.setattr(handlers.db, "salvar_usuario", falhar)
    await bot_teste.enviar("/peso")
    assert "Erro ao processar um update" in caplog.text
    assert "defeito no código" in caplog.text


@pytest.mark.asyncio
async def test_resposta_de_erro_que_falha_nao_gera_novo_erro(bot_teste, monkeypatch, caplog):
    async def falhar(*_):
        raise ValueError("defeito no código")

    async def telegram_fora(*_, **__):
        raise NetworkError("telegram fora do ar")

    monkeypatch.setattr(handlers.db, "salvar_usuario", falhar)
    monkeypatch.setattr(Message, "reply_text", telegram_fora)

    assert await bot_teste.enviar("/peso") == []
    assert "Não consegui avisar a pessoa sobre o erro" in caplog.text

    # O bot segue vivo: a mensagem seguinte é processada normalmente.
    monkeypatch.undo()
    assert await bot_teste.enviar("/id") == [f"ID deste chat: {CHAT_AUTORIZADO}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("erro", [ValueError("x"), OSError("x")])
async def test_erro_sem_mensagem_para_responder_nao_quebra(bot_teste, erro):
    # Update sem mensagem: erro fora de um comando.
    await handlers.tratar_erro(Update(update_id=1), SimpleNamespace(error=erro))
    await handlers.tratar_erro(None, SimpleNamespace(error=erro))


@pytest.mark.asyncio
async def test_tratar_erro_sem_update_nao_quebra():
    context = SimpleNamespace(error=OSError("rede"))
    await handlers.tratar_erro(None, context)
