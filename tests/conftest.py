"""Fixtures compartilhadas: banco de teste (kally_teste), bot sem rede, relógio e banco falsos."""

import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import asyncpg
import pytest
import pytest_asyncio
from telegram import Update
from telegram.ext import Application
from telegram.request import BaseRequest

from app import db, handlers
from app.gemini import ItemEstimado
from app.main import registrar_handlers

# Nome fixo: nunca vem do ambiente, para o DROP DATABASE abaixo não atingir o banco real.
BANCO_DE_TESTE = "kally_teste"
BANCO_DE_MANUTENCAO = "postgres"

CHAT_AUTORIZADO = -100123
CHAT_NAO_AUTORIZADO = -999
JOAO = 111
MARIA = 222

# Horário padrão do /r no bot_teste e o "agora" padrão do relógio falso: 5 min depois.
MOMENTO_PADRAO = datetime(2026, 11, 1, 15, 0, tzinfo=timezone.utc)
AGORA = datetime(2026, 11, 1, 15, 5, tzinfo=timezone.utc)
# message_id padrão da mensagem do bot com o botão, nos cliques.
MENSAGEM_DO_BOT = 50


# --- Itens do Gemini e linhas da base, para os testes do /r ---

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


# --- Banco de teste ---

def recusar_banco_real(nome_do_banco_real: str | None) -> None:
    """Se o banco do bot se chamasse kally_teste, recriá-lo apagaria os dados reais."""
    if nome_do_banco_real == BANCO_DE_TESTE:
        pytest.fail(f"POSTGRES_DB não pode ser {BANCO_DE_TESTE}: os testes apagam esse banco.")


def _dados_de_conexao() -> dict:
    return {
        "host": os.environ["POSTGRES_HOST"],
        "port": int(os.environ["POSTGRES_PORT"]),
        "user": os.environ["POSTGRES_USER"],
        "password": os.environ["POSTGRES_PASSWORD"],
    }


async def _recriar_banco(criar: bool) -> None:
    """Sempre pelo banco de manutenção, nunca pelo POSTGRES_DB."""
    conexao = await asyncpg.connect(database=BANCO_DE_MANUTENCAO, **_dados_de_conexao())
    try:
        # DROP e CREATE em execute separados: nenhum dos dois roda dentro de transação.
        await conexao.execute(f'DROP DATABASE IF EXISTS "{BANCO_DE_TESTE}" WITH (FORCE)')
        if criar:
            await conexao.execute(f'CREATE DATABASE "{BANCO_DE_TESTE}"')
    finally:
        await conexao.close()


@pytest_asyncio.fixture
async def pool_teste():
    """Pool de um kally_teste recém-criado, com as migrações reais, apagado ao final.

    Banco inacessível faz o teste falhar: nada aqui captura o erro nem pula o teste.
    """
    recusar_banco_real(os.environ.get("POSTGRES_DB"))
    await _recriar_banco(criar=True)
    try:
        # Direto no asyncpg: db.criar_pool() usa o POSTGRES_DB, que é o banco real.
        pool = await asyncpg.create_pool(
            database=BANCO_DE_TESTE,
            min_size=1,
            max_size=3,
            **_dados_de_conexao(),
        )
        try:
            atual = await pool.fetchval("SELECT current_database()")
            if atual != BANCO_DE_TESTE:
                pytest.fail(f"Conectado ao banco errado: {atual}")
            await db.aplicar_migracoes(pool)
            yield pool
        finally:
            await pool.close()
    finally:
        await _recriar_banco(criar=False)


# --- Bot real do PTB, com requisições falsas ---

class RequisicaoFalsa(BaseRequest):
    """Responde como a API do Telegram, sem rede, e guarda os textos que o bot enviou.

    `eventos` guarda, na ordem, ("acao", chat_id, action) e ("mensagem", texto).
    `teclados` guarda o reply_markup de cada sendMessage (ou None), alinhado com `enviadas`.
    Com `falhar_acoes`, o sendChatAction devolve erro 400 e o PTB lança BadRequest.
    Com `falhar_mensagens`, o sendMessage é registrado e depois devolve erro 400.

    Cliques (T6):
    - `respostas_clique`: o texto de cada answerCallbackQuery (None quando vazio);
    - `edicoes`: cada editMessageText, como dict com chat_id, message_id, texto e teclado;
    - `botoes_removidos`: (chat_id, message_id) de cada editMessageReplyMarkup.
    Também entram nos `eventos`: ("resposta_clique", texto), ("edicao", texto, teclado) e
    ("botao_removido", message_id, teclado). As falhas (erro 400, depois de registrar) são ligadas por
    `falhar_respostas_clique`, `falhar_remover_botao` e `falhar_edicoes`, este um conjunto
    com os textos cuja edição falha.
    `nao_modificadas` é um conjunto de textos cuja edição é registrada e depois recusada com o
    "message is not modified" do Telegram (Q8). Se o mesmo texto estiver também em
    `falhar_edicoes`, vale o `falhar_edicoes`.
    """

    def __init__(self) -> None:
        self.enviadas: list[str] = []
        self.teclados: list[dict | None] = []
        self.eventos: list[tuple] = []
        self.falhar_acoes = False
        self.falhar_mensagens = False
        self.respostas_clique: list[str | None] = []
        self.edicoes: list[dict] = []
        self.botoes_removidos: list[tuple[int, int]] = []
        self.falhar_respostas_clique = False
        self.falhar_remover_botao = False
        self.falhar_edicoes: set[str] = set()
        self.nao_modificadas: set[str] = set()

    @property
    def read_timeout(self) -> None:
        return None

    async def initialize(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    async def do_request(self, url, method, request_data=None, **_):
        metodo = url.rsplit("/", maxsplit=1)[-1]
        if metodo == "getMe":
            resultado = {"id": 1, "is_bot": True, "first_name": "KALLY", "username": "KallyBot"}
        elif metodo == "sendMessage":
            parametros = request_data.parameters
            self.enviadas.append(parametros["text"])
            self.teclados.append(parametros.get("reply_markup"))
            self.eventos.append(("mensagem", parametros["text"]))
            if self.falhar_mensagens:
                corpo = {"ok": False, "error_code": 400, "description": "Bad Request: mensagem recusada"}
                return 400, json.dumps(corpo).encode()
            resultado = {
                "message_id": 1,
                "date": 0,
                "chat": {"id": parametros["chat_id"], "type": "group"},
                "text": parametros["text"],
            }
        elif metodo == "sendChatAction":
            parametros = request_data.parameters
            self.eventos.append(("acao", parametros["chat_id"], parametros["action"]))
            if self.falhar_acoes:
                corpo = {"ok": False, "error_code": 400, "description": "Bad Request: ação recusada"}
                return 400, json.dumps(corpo).encode()
            resultado = True
        elif metodo == "answerCallbackQuery":
            texto = request_data.parameters.get("text")
            self.respostas_clique.append(texto)
            self.eventos.append(("resposta_clique", texto))
            if self.falhar_respostas_clique:
                return _erro_400("Bad Request: query is too old")
            resultado = True
        elif metodo == "editMessageText":
            parametros = request_data.parameters
            teclado = parametros.get("reply_markup")
            self.edicoes.append(
                {
                    "chat_id": parametros["chat_id"],
                    "message_id": parametros["message_id"],
                    "texto": parametros["text"],
                    "teclado": teclado,
                }
            )
            self.eventos.append(("edicao", parametros["text"], teclado))
            if parametros["text"] in self.falhar_edicoes:
                return _erro_400("Bad Request: message can't be edited")
            if parametros["text"] in self.nao_modificadas:
                return _erro_400(
                    "Bad Request: message is not modified: specified new message content and "
                    "reply markup are exactly the same as a current content and reply markup "
                    "of the message"
                )
            resultado = {
                "message_id": parametros["message_id"],
                "date": 1,
                "chat": {"id": parametros["chat_id"], "type": "group"},
                "text": parametros["text"],
            }
        elif metodo == "editMessageReplyMarkup":
            parametros = request_data.parameters
            self.botoes_removidos.append((parametros["chat_id"], parametros["message_id"]))
            self.eventos.append(
                ("botao_removido", parametros["message_id"], parametros.get("reply_markup"))
            )
            if self.falhar_remover_botao:
                return _erro_400("Bad Request: message can't be edited")
            resultado = True
        else:
            resultado = True
        return 200, json.dumps({"ok": True, "result": resultado}).encode()


def _erro_400(descricao: str) -> tuple[int, bytes]:
    return 400, json.dumps({"ok": False, "error_code": 400, "description": descricao}).encode()


@pytest_asyncio.fixture
async def bot_teste():
    """Application real com os handlers de produção. `enviar` entrega um update ao bot."""
    requisicao = RequisicaoFalsa()
    app = (
        Application.builder()
        .token("123:abc")
        .request(requisicao)
        .get_updates_request(RequisicaoFalsa())
        .build()
    )
    registrar_handlers(app)
    app.bot_data.update(
        allowed_chat_ids={CHAT_AUTORIZADO},
        gemini=object(),
        gemini_modelo="modelo-falso",
        pool=object(),
    )
    await app.initialize()
    contador = {"update_id": 0}

    async def enviar(
        texto: str,
        chat_id: int = CHAT_AUTORIZADO,
        usuario: tuple[int, str] = (JOAO, "João"),
        momento: datetime = MOMENTO_PADRAO,
    ) -> list[str]:
        """Processa a mensagem e devolve só o que o bot respondeu a ela."""
        contador["update_id"] += 1
        comando = texto.split(maxsplit=1)[0] if texto.startswith("/") else None
        entidades = [{"type": "bot_command", "offset": 0, "length": len(comando)}] if comando else []
        update = Update.de_json(
            {
                "update_id": contador["update_id"],
                "message": {
                    "message_id": contador["update_id"],
                    "date": int(momento.timestamp()),
                    "chat": {"id": chat_id, "type": "group"},
                    "from": {"id": usuario[0], "is_bot": False, "first_name": usuario[1]},
                    "text": texto,
                    "entities": entidades,
                },
            },
            app.bot,
        )
        ja_enviadas = len(requisicao.enviadas)
        await app.process_update(update)
        return requisicao.enviadas[ja_enviadas:]

    async def clicar(
        dados: str,
        mensagem_id: int = MENSAGEM_DO_BOT,
        chat_id: int = CHAT_AUTORIZADO,
        usuario: tuple[int, str] = (JOAO, "João"),
        acessivel: bool = True,
    ) -> None:
        """Entrega o clique num botão da mensagem `mensagem_id` do bot.

        Com `acessivel=False`, a mensagem chega como InaccessibleMessage (date 0), como o
        Telegram manda para mensagens antigas.
        """
        contador["update_id"] += 1
        mensagem = {"message_id": mensagem_id, "chat": {"id": chat_id, "type": "group"}}
        if acessivel:
            mensagem |= {
                "date": int(MOMENTO_PADRAO.timestamp()),
                "from": {"id": 1, "is_bot": True, "first_name": "KALLY"},
                "text": handlers.TEXTO_FALHA_GEMINI,
            }
        else:
            mensagem["date"] = 0
        update = Update.de_json(
            {
                "update_id": contador["update_id"],
                "callback_query": {
                    "id": str(contador["update_id"]),
                    "from": {"id": usuario[0], "is_bot": False, "first_name": usuario[1]},
                    "chat_instance": "1",
                    "data": dados,
                    "message": mensagem,
                },
            },
            app.bot,
        )
        await app.process_update(update)

    yield SimpleNamespace(app=app, enviar=enviar, clicar=clicar, requisicao=requisicao)
    await app.shutdown()


@pytest.fixture
def gemini_falso(monkeypatch, bot_teste):
    """Troca o gemini.estimar: `resposta` define o retorno e `chamadas` guarda os textos.

    Registra ("gemini", texto) nos `eventos` da requisição, para os testes conferirem
    a ordem em relação ao "digitando…" e à resposta.
    """
    falso = SimpleNamespace(chamadas=[], resposta=None, erro=None)

    async def estimar(cliente, modelo, texto):
        bot_teste.requisicao.eventos.append(("gemini", texto))
        falso.chamadas.append(texto)
        if falso.erro:
            raise falso.erro
        return falso.resposta

    monkeypatch.setattr(handlers.gemini, "estimar", estimar)
    return falso


@pytest.fixture
def relogio(monkeypatch):
    """Troca o relógio do handlers: `datetime.now(tz)` devolve `relogio.agora` no fuso pedido.

    Só o `now` muda; o resto do datetime continua o de verdade. Comece em AGORA e mude
    `relogio.agora` no teste quando precisar.
    """
    relogio = SimpleNamespace(agora=AGORA)

    class DatetimeFalso(datetime):
        @classmethod
        def now(cls, tz=None):
            return relogio.agora.astimezone(tz)

    monkeypatch.setattr(handlers, "datetime", DatetimeFalso)
    return relogio


@pytest.fixture
def banco_falso_r(monkeypatch):
    """Troca as funções do db usadas pelo /r por versões em memória e guarda as chamadas.

    O registrar_refeicao devolve sempre 1420 como total do dia.
    """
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
