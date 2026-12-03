"""Pedidos que falharam guardados em memória e o botão "Tentar novamente" (RN-017, P5 a P7, P11)."""

from datetime import datetime, timedelta, timezone

from telegram import InlineKeyboardMarkup

from app.handlers import (
    ROTULO_TENTAR,
    VALIDADE_PENDENTE,
    guardar_pendente,
    retirar_pendente,
    teclado_tentar,
)

CHAT = -100123
OUTRO_CHAT = -100456
MOMENTO = datetime(2026, 11, 1, 15, 0, tzinfo=timezone.utc)


def criar_pendente(momento: datetime = MOMENTO, descricao: str = "arroz") -> dict:
    return {
        "telegram_id": 111,
        "nome": "João",
        "descricao": descricao,
        "texto_limpo": descricao,
        "momento": momento,
    }


# --- validade (P7) ---

def test_validade_de_7_dias():
    assert VALIDADE_PENDENTE == timedelta(days=7)


# --- guardar e retirar ---

def test_guardar_usa_a_chave_e_os_campos_recebidos():
    pendentes = {}
    pendente = criar_pendente()
    guardar_pendente(pendentes, (CHAT, 10), pendente, MOMENTO)
    assert pendentes == {(CHAT, 10): pendente}


def test_retirar_devolve_e_remove():
    pendentes = {}
    pendente = criar_pendente()
    guardar_pendente(pendentes, (CHAT, 10), pendente, MOMENTO)

    assert retirar_pendente(pendentes, (CHAT, 10), MOMENTO + timedelta(hours=1)) == pendente
    assert pendentes == {}


def test_retirar_inexistente_devolve_none():
    assert retirar_pendente({}, (CHAT, 10), MOMENTO) is None


def test_retirar_duas_vezes_devolve_none_na_segunda():
    pendentes = {}
    guardar_pendente(pendentes, (CHAT, 10), criar_pendente(), MOMENTO)

    assert retirar_pendente(pendentes, (CHAT, 10), MOMENTO) is not None
    assert retirar_pendente(pendentes, (CHAT, 10), MOMENTO) is None


def test_com_exatamente_7_dias_ainda_vale():
    # Decisão: o limite é inclusivo (passou de 7 dias, venceu).
    pendentes = {}
    pendente = criar_pendente()
    guardar_pendente(pendentes, (CHAT, 10), pendente, MOMENTO)

    assert retirar_pendente(pendentes, (CHAT, 10), MOMENTO + timedelta(days=7)) == pendente


def test_com_7_dias_e_1_segundo_venceu_e_sai_da_memoria():
    pendentes = {}
    guardar_pendente(pendentes, (CHAT, 10), criar_pendente(), MOMENTO)

    assert retirar_pendente(pendentes, (CHAT, 10), MOMENTO + timedelta(days=7, seconds=1)) is None
    assert pendentes == {}


def test_validade_nao_depende_do_fuso_de_agora():
    # Mesmo instante escrito em São Paulo (UTC-3): a conta é entre instantes, não entre relógios.
    sao_paulo = timezone(timedelta(hours=-3))
    agora = (MOMENTO + timedelta(days=7)).astimezone(sao_paulo)
    pendentes = {(CHAT, 10): criar_pendente()}

    assert retirar_pendente(pendentes, (CHAT, 10), agora) is not None


def test_a_chave_separa_chats_e_mensagens():
    pendentes = {}
    a, b, c = criar_pendente(descricao="a"), criar_pendente(descricao="b"), criar_pendente(descricao="c")
    guardar_pendente(pendentes, (CHAT, 10), a, MOMENTO)
    guardar_pendente(pendentes, (CHAT, 11), b, MOMENTO)
    guardar_pendente(pendentes, (OUTRO_CHAT, 10), c, MOMENTO)

    assert retirar_pendente(pendentes, (OUTRO_CHAT, 10), MOMENTO) is c
    assert retirar_pendente(pendentes, (CHAT, 11), MOMENTO) is b
    assert retirar_pendente(pendentes, (CHAT, 10), MOMENTO) is a


def test_guardar_sobrescreve_a_mesma_chave():
    pendentes = {}
    novo = criar_pendente(descricao="feijão")
    guardar_pendente(pendentes, (CHAT, 10), criar_pendente(), MOMENTO)
    guardar_pendente(pendentes, (CHAT, 10), novo, MOMENTO)
    assert pendentes == {(CHAT, 10): novo}


# --- limpeza dos vencidos (P7) ---

def test_guardar_limpa_os_vencidos():
    agora = MOMENTO + timedelta(days=30)
    pendentes = {
        (CHAT, 1): criar_pendente(agora - timedelta(days=7, seconds=1)),
        (CHAT, 2): criar_pendente(agora - timedelta(days=7)),
        (CHAT, 3): criar_pendente(agora - timedelta(hours=1)),
    }

    guardar_pendente(pendentes, (CHAT, 4), criar_pendente(agora), agora)

    assert set(pendentes) == {(CHAT, 2), (CHAT, 3), (CHAT, 4)}


def test_guardar_sem_vencidos_nao_remove_nada():
    pendentes = {(CHAT, 1): criar_pendente(), (OUTRO_CHAT, 2): criar_pendente()}
    guardar_pendente(pendentes, (CHAT, 3), criar_pendente(), MOMENTO + timedelta(days=1))
    assert set(pendentes) == {(CHAT, 1), (OUTRO_CHAT, 2), (CHAT, 3)}


def test_guardar_de_novo_o_mesmo_pedido_restaura_ele():
    # P11: quando o clique falhar de novo, a T6 devolve o pedido com o guardar_pendente.
    pendentes = {}
    pendente = criar_pendente()
    guardar_pendente(pendentes, (CHAT, 10), pendente, MOMENTO)

    agora = MOMENTO + timedelta(days=1)
    retirado = retirar_pendente(pendentes, (CHAT, 10), agora)
    guardar_pendente(pendentes, (CHAT, 10), retirado, agora)

    assert pendentes == {(CHAT, 10): pendente}
    assert retirar_pendente(pendentes, (CHAT, 10), agora) is pendente


# --- teclado (P6) ---

def test_teclado_tentar_tem_o_rotulo_e_o_callback():
    teclado = teclado_tentar(42)
    assert isinstance(teclado, InlineKeyboardMarkup)
    assert len(teclado.inline_keyboard) == 1
    assert len(teclado.inline_keyboard[0]) == 1
    botao = teclado.inline_keyboard[0][0]
    assert botao.text == ROTULO_TENTAR == "🔄 Tentar novamente"
    assert botao.callback_data == "tentar:42"


def test_callback_data_cabe_em_64_bytes():
    # O message_id é positivo; 2**63 - 1 tem 19 dígitos: "tentar:" + 19 = 26 bytes.
    tamanhos = [
        len(teclado_tentar(message_id).inline_keyboard[0][0].callback_data.encode("utf-8"))
        for message_id in [1, 2**31 - 1, 2**63 - 1]
    ]
    assert tamanhos == [8, 17, 26]
    assert max(tamanhos) <= 64
