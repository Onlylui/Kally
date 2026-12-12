"""Handlers do bot: filtro de chats autorizados, /id, /peso, /r e o botão "Tentar novamente"."""

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

import asyncpg
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.error import BadRequest
from telegram.ext import ApplicationHandlerStop, ContextTypes

from app import db, gemini

logger = logging.getLogger(__name__)

# RN-001: o dia é contado no fuso de São Paulo, nunca no fuso do sistema.
FUSO = ZoneInfo("America/Sao_Paulo")

# Lista própria (sem locale, que depende do sistema). Índice = date.weekday(): 0 é segunda.
DIAS_DA_SEMANA = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]

PESO_MINIMO = Decimal("30")
PESO_MAXIMO = Decimal("300")

# Número com até 2 casas (vírgula ou ponto), com "kg" opcional, colado ou separado.
_PESO = re.compile(r"(\d+)(?:[.,](\d{1,2}))?\s*(?:kg)?", re.IGNORECASE | re.ASCII)

TEXTO_PESO_FORA_DA_FAIXA = "Peso fora do esperado (30 a 300 kg). Ex.: /peso 82,4"
TEXTO_PESO_NAO_ENTENDI = "Não entendi o peso. Ex.: /peso 82,4"

LIMITE_DESCRICAO = 500

TEXTO_R_SEM_DESCRICAO = "Descreva o que comeu, ex.: /r 150 g de arroz e 1 filé de frango"
TEXTO_R_MUITO_LONGO = "Descrição muito longa. Use até 500 caracteres."
TEXTO_R_NENHUM_ALIMENTO = (
    "Não identifiquei nenhum alimento. Descreva o que comeu, ex.: /r 150 g de arroz e 1 filé de frango"
)
TEXTO_FALHA_GEMINI = "Não consegui estimar agora. Nada foi registrado."
TEXTO_TENTANDO_DE_NOVO = "Tentando de novo…"
TEXTO_PEDIDO_EXPIRADO = "Esse pedido expirou. Mande o /r de novo."
TEXTO_SO_O_DONO = "Só {nome} pode tentar novamente."
ROTULO_TENTAR = "🔄 Tentar novamente"
# Não diz "nada foi registrado": a confirmação do commit pode se perder com a refeição já gravada.
TEXTO_BANCO_FORA_DO_AR = "Não consegui confirmar o registro agora. Tente de novo em instantes."
TEXTO_ERRO_INESPERADO = "Algo deu errado. Tente de novo em instantes."

# D-049: o Telegram apaga o "digitando…" em uns 5 s; renovar a cada 4 s deixa 1 s de folga.
DIGITANDO_RENOVAR_SEGUNDOS = 4
DIGITANDO_LIMITE_SEGUNDOS = 2  # limite de cada envio do "digitando…"

# P7: um pedido que falhou pode ser repetido pelo botão por até 7 dias desde o /r.
VALIDADE_PENDENTE = timedelta(days=7)

# callback_data do botão: "tentar:<message_id do /r>" (P6).
_CALLBACK_TENTAR = re.compile(r"tentar:(\d+)", re.ASCII)


def eh_comando_id(texto: str | None) -> bool:
    """Diz se o texto é o comando /id (aceita também /id@nome_do_bot)."""
    if not texto:
        return False
    partes = texto.split(maxsplit=1)
    if not partes:
        return False
    comando = partes[0].split("@", maxsplit=1)[0]
    return comando.lower() == "/id"


def deve_processar(chat_id: int | None, texto: str | None, permitidos: set[int]) -> bool:
    """RN-002: só processa chats autorizados; o /id passa em qualquer chat."""
    if chat_id is not None and chat_id in permitidos:
        return True
    return eh_comando_id(texto)


async def filtrar_chats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Roda antes de todos os outros handlers e barra os chats não autorizados (RN-002)."""
    # No PTB, um erro aqui não impede os handlers seguintes de rodarem.
    # Por isso, se o filtro falhar, o update é barrado.
    try:
        permitidos: set[int] = context.bot_data["allowed_chat_ids"]
        chat = update.effective_chat
        mensagem = update.effective_message
        chat_id = chat.id if chat else None
        texto = mensagem.text if mensagem else None
        autorizado = deve_processar(chat_id, texto, permitidos)
    except Exception:
        logger.exception("Erro no filtro de chats; update barrado")
        raise ApplicationHandlerStop from None

    if not autorizado:
        logger.info("Update ignorado: chat %s não autorizado", chat_id)
        raise ApplicationHandlerStop


async def comando_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/id: responde com o ID do chat, para configurar o ALLOWED_CHAT_IDS."""
    await update.effective_message.reply_text(f"ID deste chat: {update.effective_chat.id}")


# --- /peso (RN-012) ---

def ler_peso(texto: str) -> Decimal | None:
    """Lê o peso digitado: 82,4 · 82.4 · 82 · 82,4kg · 82,4 kg. Qualquer outra coisa é None.

    Não confere a faixa de 30 a 300 kg: isso é com peso_na_faixa.
    """
    achado = _PESO.fullmatch(texto.strip())
    if not achado:
        return None
    inteiro, decimais = achado.groups()
    return Decimal(f"{inteiro}.{decimais}" if decimais else inteiro)


def peso_na_faixa(peso: Decimal) -> bool:
    """RN-012: aceita de 30 a 300 kg, com os limites."""
    return PESO_MINIMO <= peso <= PESO_MAXIMO


def formatar_peso(peso: Decimal) -> str:
    """Vírgula decimal, sem zeros sobrando à direita: 82.40 → 82,4; 82.00 → 82."""
    texto = format(peso, "f")
    if "." in texto:
        texto = texto.rstrip("0").rstrip(".")
    return texto.replace(".", ",")


def formatar_data(dia: date) -> str:
    """DD/MM. Ex.: 28/10"""
    return dia.strftime("%d/%m")


def formatar_dia_semana(dia: date) -> str:
    """Dia da semana abreviado e DD/MM. Ex.: dom 01/11"""
    return f"{DIAS_DA_SEMANA[dia.weekday()]} {formatar_data(dia)}"


def data_hora_sao_paulo(momento: datetime) -> tuple[date, time]:
    """Converte o horário de envio da mensagem (UTC) para data e hora de São Paulo (RN-001, RN-007)."""
    local = momento.astimezone(FUSO)
    return local.date(), local.time().replace(microsecond=0)


def resposta_peso_registrado(nome: str, peso: Decimal, anterior: tuple[Decimal, date] | None) -> str:
    if anterior is None:
        return f"{nome}: {formatar_peso(peso)} kg registrado (primeira pesagem)"
    peso_anterior, data_anterior = anterior
    return (
        f"{nome}: {formatar_peso(peso)} kg registrado "
        f"(anterior: {formatar_peso(peso_anterior)} kg em {formatar_data(data_anterior)})"
    )


def resposta_ultimo_peso(nome: str, ultimo: tuple[Decimal, date] | None) -> str:
    if ultimo is None:
        return f"{nome}: nenhuma pesagem registrada ainda. Ex.: /peso 82,4"
    peso, dia = ultimo
    return f"{nome}: {formatar_peso(peso)} kg em {formatar_dia_semana(dia)}"


async def comando_peso(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/peso 82,4 registra; /peso sozinho mostra a última pesagem (RN-012)."""
    mensagem = update.effective_message
    usuario = update.effective_user
    pool = context.bot_data["pool"]
    nome = usuario.first_name

    # Cria o usuário no primeiro comando e mantém o nome atualizado.
    await db.salvar_usuario(pool, usuario.id, nome)

    texto = " ".join(context.args or [])
    if not texto.strip():
        ultimo = await db.ultimo_peso(pool, usuario.id)
        await mensagem.reply_text(resposta_ultimo_peso(nome, ultimo))
        return

    peso = ler_peso(texto)
    if peso is None:
        await mensagem.reply_text(TEXTO_PESO_NAO_ENTENDI)
        return
    if not peso_na_faixa(peso):
        await mensagem.reply_text(TEXTO_PESO_FORA_DA_FAIXA)
        return

    # RN-007: vale o horário de envio da mensagem, não o do processamento.
    data, hora = data_hora_sao_paulo(mensagem.date)
    anterior = await db.registrar_peso(pool, usuario.id, update.effective_chat.id, peso, data, hora)
    await mensagem.reply_text(resposta_peso_registrado(nome, peso, anterior))


# --- /r (RN-013, RN-016, RN-017) ---

def extrair_descricao(texto: str) -> str:
    """Tira o /r ou /r@bot e devolve o resto como a pessoa escreveu, com as quebras de linha."""
    partes = texto.split(maxsplit=1)
    return partes[1] if len(partes) > 1 else ""


def limpar_descricao(texto: str) -> str:
    """Reduz os espaços repetidos em cada linha e remove as linhas vazias."""
    linhas = [" ".join(linha.split()) for linha in texto.splitlines()]
    return "\n".join(linha for linha in linhas if linha)


def para_decimal(valor: float) -> Decimal:
    """Passa por str para o Decimal não herdar o erro de representação do float."""
    return Decimal(str(valor))


def alimentos_para_salvar(itens: list[gemini.ItemEstimado]) -> list[dict]:
    """Monta as linhas de `alimentos` com o nome do Gemini normalizado (D-043)."""
    return [
        {
            "nome": gemini.normalizar_nome(item.nome),
            "kcal_100g": para_decimal(item.kcal_100g),
            "proteina_100g": para_decimal(item.proteina_100g),
            "carbo_100g": para_decimal(item.carbo_100g),
            "gordura_100g": para_decimal(item.gordura_100g),
            "porcao_g": para_decimal(item.porcao_g),
            "porcao_nome": item.porcao_nome.strip(),
        }
        for item in itens
    ]


def _proporcional(valor_100g: Decimal, gramas: Decimal, casas: str) -> Decimal:
    return (valor_100g * gramas / 100).quantize(Decimal(casas), rounding=ROUND_HALF_UP)


def calcular_itens(itens: list[gemini.ItemEstimado], base: dict) -> list[dict]:
    """Calcula cada item com os valores da base e os gramas do Gemini (etapa 3, P2).

    Kcal inteira e macros com 1 casa (etapa 3, P4).
    """
    calculados = []
    for item in itens:
        alimento = base[gemini.normalizar_nome(item.nome)]
        gramas = para_decimal(item.gramas)
        calculados.append(
            {
                "alimento_id": alimento["id"],
                "nome": item.nome.strip(),  # a resposta usa o nome como veio do Gemini (etapa 3, P10)
                "texto": item.texto.strip(),
                "gramas": gramas,
                "kcal": _proporcional(alimento["kcal_100g"], gramas, "1"),
                "proteina_g": _proporcional(alimento["proteina_100g"], gramas, "0.1"),
                "carbo_g": _proporcional(alimento["carbo_100g"], gramas, "0.1"),
                "gordura_g": _proporcional(alimento["gordura_100g"], gramas, "0.1"),
            }
        )
    return calculados


def formatar_kcal(kcal: int | Decimal) -> str:
    """Inteiro com ponto no milhar. Ex.: 1420 → 1.420"""
    return f"{int(kcal):,}".replace(",", ".")


def formatar_gramas(gramas: Decimal) -> str:
    """No máximo 1 casa, com vírgula. Ex.: 150.0 → 150; 62.5 → 62,5"""
    return formatar_peso(gramas.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def resposta_refeicao(
    nome: str,
    itens: list[dict],
    total_dia: int,
    data: date,
    hoje: date,
    ignorados: list[str],
) -> str:
    """Monta a resposta do /r. `hoje` entra por parâmetro para o texto não depender do relógio."""
    kcal = sum(item["kcal"] for item in itens)
    dia = "total hoje" if data == hoje else f"total de {formatar_data(data)}"
    linhas = [
        f"{nome}: +{formatar_kcal(kcal)} kcal · {dia}: {formatar_kcal(total_dia)} kcal",
        " · ".join(
            f"{item['nome']} {formatar_gramas(item['gramas'])} g · {formatar_kcal(item['kcal'])} kcal"
            for item in itens
        ),
    ]
    trechos = [trecho.strip() for trecho in ignorados if trecho.strip()]
    if trechos:
        linhas.append(f"Ignorei: {', '.join(trechos)}")
    return "\n".join(linhas)


async def mandar_digitando(bot: Bot, chat_id: int) -> None:
    """Um "digitando…". Falha ou demora só perde este envio: vai para o log e segue (D-049)."""
    try:
        # Lido aqui dentro, e não como padrão de parâmetro, para os testes poderem trocar.
        async with asyncio.timeout(DIGITANDO_LIMITE_SEGUNDOS):
            await bot.send_chat_action(chat_id, ChatAction.TYPING)
    except Exception as erro:
        # Só o tipo do erro: a mensagem pode trazer dados da requisição.
        logger.warning("Aviso de digitando falhou: %s", type(erro).__name__)


async def _renovar_digitando(
    bot: Bot, chat_id: int, dormir: Callable[[float], Awaitable[None]]
) -> None:
    """Renova o "digitando…" até ser cancelada por quem a criou."""
    while True:
        await dormir(DIGITANDO_RENOVAR_SEGUNDOS)
        await mandar_digitando(bot, chat_id)


@asynccontextmanager
async def digitando(
    bot: Bot,
    chat_id: int,
    # dormir existe só para os testes.
    dormir: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> AsyncIterator[None]:
    """Mantém o "digitando…" visível enquanto o bloco roda (D-049).

    O primeiro sai na hora; os seguintes, a cada DIGITANDO_RENOVAR_SEGUNDOS, numa tarefa
    paralela. Fica fora do orçamento do Gemini e para ao sair, com ou sem erro.
    """
    # O primeiro é aguardado: numa resposta rápida, a tarefa nem chegaria a rodar.
    await mandar_digitando(bot, chat_id)
    tarefa = asyncio.create_task(_renovar_digitando(bot, chat_id, dormir))
    try:
        yield
    finally:
        tarefa.cancel()
        # `asyncio.wait` espera a tarefa terminar sem lançar o CancelledError dela.
        # Um `await tarefa` lançaria esse erro, e não daria para distinguir do
        # cancelamento do próprio /r (bot desligando), que precisa continuar subindo.
        await asyncio.wait([tarefa])


async def processar_refeicao(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    usuario_id: int,
    nome: str,
    descricao: str,
    texto_limpo: str,
    momento: datetime,
) -> str:
    """Estima com o Gemini, grava a refeição e devolve o texto da resposta.

    `momento` é o horário de envio do /r (RN-007, P8). FalhaGemini e erros de banco sobem
    para quem chamou. Não salva o usuário: quem chama já fez isso.
    """
    pool = context.bot_data["pool"]

    # RN-017 / D-049: "digitando…" visível nas tentativas, nas esperas e na gravação.
    async with digitando(context.bot, chat_id):
        estimativa = await gemini.estimar(
            context.bot_data["gemini"],
            context.bot_data["gemini_modelo"],
            texto_limpo,
        )

        if not estimativa.itens:
            return TEXTO_R_NENHUM_ALIMENTO

        # RN-007: vale o horário de envio da mensagem, não o do processamento.
        data, hora = data_hora_sao_paulo(momento)

        base = await db.salvar_alimentos(pool, alimentos_para_salvar(estimativa.itens))
        itens = calcular_itens(estimativa.itens, base)
        total_dia = await db.registrar_refeicao(
            pool,
            usuario_id,
            chat_id,
            descricao,
            int(sum(item["kcal"] for item in itens)),
            sum(item["proteina_g"] for item in itens),
            sum(item["carbo_g"] for item in itens),
            sum(item["gordura_g"] for item in itens),
            data,
            hora,
            itens,
        )

        # O relógio só decide o texto ("hoje" ou a data), nunca o dia da refeição (etapa 3, P5).
        hoje = datetime.now(FUSO).date()
        return resposta_refeicao(nome, itens, total_dia, data, hoje, estimativa.ignorados)


# --- Pedidos que falharam, para o botão "Tentar novamente" (RN-017, P5 a P7) ---
#
# Ficam em bot_data["pendentes"], só em memória: reiniciar o bot perde todos (P6).
# Chave: (chat_id, message_id do /r). Valor: {"telegram_id", "nome", "descricao",
# "texto_limpo", "momento"}, em que `momento` é o message.date do /r, em UTC (RN-007, P8).

def _vencido(pendente: dict, agora: datetime) -> bool:
    """P7: com exatamente 7 dias ainda vale. As duas datas têm fuso (UTC), então a
    conta não depende do fuso do sistema (RN-001)."""
    return agora - pendente["momento"] > VALIDADE_PENDENTE


def guardar_pendente(
    pendentes: dict, chave: tuple[int, int], pendente: dict, agora: datetime
) -> None:
    """Remove os vencidos e grava (ou sobrescreve) o pedido.

    Também serve para devolver o pedido quando o clique falhar de novo (P11).
    """
    # Lista as chaves antes de apagar: não dá para apagar de um dict enquanto ele é percorrido.
    vencidas = [k for k, p in pendentes.items() if _vencido(p, agora)]
    for k in vencidas:
        del pendentes[k]
    pendentes[chave] = pendente


def retirar_pendente(pendentes: dict, chave: tuple[int, int], agora: datetime) -> dict | None:
    """Tira o pedido da memória e o devolve; None se não existe ou venceu (P7).

    Síncrona de propósito: o pedido sai antes de qualquer await (P10, D-047).
    """
    pendente = pendentes.pop(chave, None)
    if pendente is None or _vencido(pendente, agora):
        return None
    return pendente


def teclado_tentar(message_id: int) -> InlineKeyboardMarkup:
    """Botão "Tentar novamente" (P6). O callback_data tem no máximo 26 bytes (limite: 64)."""
    botao = InlineKeyboardButton(ROTULO_TENTAR, callback_data=f"tentar:{message_id}")
    return InlineKeyboardMarkup([[botao]])


async def comando_r(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/r <descrição>: estima com o Gemini, grava a refeição e responde com o total do dia."""
    mensagem = update.effective_message
    usuario = update.effective_user
    pool = context.bot_data["pool"]
    nome = usuario.first_name

    # Antes das validações: com o banco fora do ar, a chamada ao Gemini não é gasta.
    await db.salvar_usuario(pool, usuario.id, nome)

    # `descricao` fica como a pessoa escreveu; só o texto limpo vai ao Gemini.
    descricao = extrair_descricao(mensagem.text)
    texto_limpo = limpar_descricao(descricao)
    if not texto_limpo:
        await mensagem.reply_text(TEXTO_R_SEM_DESCRICAO)
        return
    if len(texto_limpo) > LIMITE_DESCRICAO:
        await mensagem.reply_text(TEXTO_R_MUITO_LONGO)
        return

    chat = update.effective_chat
    try:
        texto = await processar_refeicao(
            context, chat.id, usuario.id, nome, descricao, texto_limpo, mensagem.date
        )
    except gemini.FalhaGemini:
        # RN-017 / P5: só a falha do Gemini ganha o botão. O pedido é guardado antes da resposta.
        pendentes = context.bot_data.setdefault("pendentes", {})
        guardar_pendente(
            pendentes,
            (chat.id, mensagem.message_id),
            {
                "telegram_id": usuario.id,
                "nome": nome,
                "descricao": descricao,
                "texto_limpo": texto_limpo,
                "momento": mensagem.date,
            },
            mensagem.date,  # os vencidos são medidos pela data do /r novo
        )
        await mensagem.reply_text(TEXTO_FALHA_GEMINI, reply_markup=teclado_tentar(mensagem.message_id))
        return

    await mensagem.reply_text(texto)


# --- Clique no botão "Tentar novamente" (RN-017, P7 a P11) ---

def ler_callback_tentar(dados: str | None) -> int | None:
    """Lê o message_id do /r em "tentar:<message_id>". Qualquer outro formato é None."""
    achado = _CALLBACK_TENTAR.fullmatch(dados or "")
    return int(achado.group(1)) if achado else None


async def _sem_falhar(acao: Awaitable, descricao: str) -> None:
    """Espera uma chamada ao Telegram que não pode interromper o clique.

    Se falhar, vai para o log (só o tipo do erro) e o clique segue.
    """
    try:
        await acao
    except Exception as erro:
        logger.warning("%s falhou: %s", descricao, type(erro).__name__)


def eh_mensagem_nao_modificada(erro: BaseException) -> bool:
    """O Telegram recusa a edição que deixaria a mensagem igual ("message is not modified")."""
    return isinstance(erro, BadRequest) and "message is not modified" in erro.message.lower()


async def botao_tentar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Repete o /r que falhou, editando a mensagem de falha (RN-017, P7 a P11).

    Usa o telegram_id, o nome e o momento guardados no pedido, não os de quem clicou.
    """
    query = update.callback_query
    chat_id = update.effective_chat.id
    # A mensagem do bot, com o botão. Pode ser uma InaccessibleMessage: por isso as
    # edições usam context.bot com chat_id e message_id, e não query.edit_*.
    mensagem_id = query.message.message_id
    pendentes = context.bot_data.setdefault("pendentes", {})

    r_id = ler_callback_tentar(query.data)
    if r_id is None:
        logger.warning("Clique com callback_data inválido: %r", query.data)
        await _sem_falhar(query.answer(), "Resposta ao clique")
        return
    chave = (chat_id, r_id)
    agora = datetime.now(timezone.utc)

    # Sem await entre o get e o retirar_pendente: o pedido sai da memória antes de
    # qualquer pausa, mesmo se um dia os cliques rodarem em paralelo (P10, D-047).
    pendente = pendentes.get(chave)
    if (
        pendente is not None
        and not _vencido(pendente, agora)
        and query.from_user.id != pendente["telegram_id"]
    ):
        # P9: aviso só para quem clicou; o pedido fica intacto.
        await _sem_falhar(
            query.answer(TEXTO_SO_O_DONO.format(nome=pendente["nome"])), "Aviso de só o dono"
        )
        return

    pendente = retirar_pendente(pendentes, chave, agora)
    if pendente is None:
        # P7: reinício do bot ou mais de 7 dias. O botão sai da mensagem.
        await _sem_falhar(query.answer(TEXTO_PEDIDO_EXPIRADO), "Aviso de pedido expirado")
        await _sem_falhar(
            context.bot.edit_message_reply_markup(chat_id=chat_id, message_id=mensagem_id),
            "Remoção do botão",
        )
        return

    await _sem_falhar(query.answer(), "Resposta ao clique")
    # Sem reply_markup, a edição tira o botão (P10).
    await _sem_falhar(
        context.bot.edit_message_text(TEXTO_TENTANDO_DE_NOVO, chat_id=chat_id, message_id=mensagem_id),
        "Edição para tentando de novo",
    )

    try:
        texto = await processar_refeicao(
            context,
            chat_id,
            pendente["telegram_id"],
            pendente["nome"],
            pendente["descricao"],
            pendente["texto_limpo"],
            pendente["momento"],  # RN-007 / P8: vale o horário do /r original
        )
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
    # Erro de banco ou inesperado sobe para o tratar_erro, e o pedido não volta (P11).

    await context.bot.edit_message_text(texto, chat_id=chat_id, message_id=mensagem_id)


# --- Erros ---

def eh_erro_de_banco(erro: BaseException | None) -> bool:
    """Diz se o erro veio do banco. O OSError cobre conexão recusada e banco fora da rede.

    Revisar quando o /exportar trouxer I/O de arquivo (etapa 8).
    """
    return isinstance(erro, (asyncpg.PostgresError, asyncpg.InterfaceError, OSError))


async def tratar_erro(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Registra no log qualquer erro de handler e avisa a pessoa, se houver a quem responder."""
    logger.error("Erro ao processar um update", exc_info=context.error)

    if not isinstance(update, Update):
        return
    texto = TEXTO_BANCO_FORA_DO_AR if eh_erro_de_banco(context.error) else TEXTO_ERRO_INESPERADO
    try:
        # O clique é conferido primeiro, sem passar pelo effective_message: com uma
        # InaccessibleMessage, o PTB emitiria um aviso.
        query = update.callback_query
        if query is not None and (query.data or "").startswith("tentar:") and query.message is not None:
            # Clique no botão: a mensagem "Tentando de novo…" vira o aviso, sem botão.
            await context.bot.edit_message_text(
                texto, chat_id=query.message.chat.id, message_id=query.message.message_id
            )
            return

        mensagem = update.effective_message
        if mensagem is None:
            return
        await mensagem.reply_text(texto)
    except Exception:
        logger.exception("Não consegui avisar a pessoa sobre o erro")
