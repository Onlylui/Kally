# Andamento do KALLY

Onde o projeto está no [roteiro](bot-dieta-planejamento.md#9-roteiro-de-desenvolvimento). **Leia este arquivo antes de começar qualquer etapa** e atualize-o quando uma etapa for aprovada pelo usuário.

**Etapa atual:** 5 — `/meta` (em andamento: T1, docs e decisões, feita em 14/12/2026; próxima: T2)
**Última atualização:** 14/12/2026

Etapa 4 aprovada em 14/12/2026: revisão do `kally-revisor` em 12/12/2026 (ressalvas só de docs e comentários, já corrigidas), 460 testes passando no Docker local e teste do usuário no Telegram.

---

## Etapas

Roteiro revisto em 14/12/2026 ([D-052](decisoes.md#d-052--novo-roteiro-com-o-meta)).

| # | Etapa | Status | Plano |
|---|---|---|---|
| 1 | Bot papagaio, `/id` e filtro de `ALLOWED_CHAT_IDS` | ✅ concluída | — |
| 2 | Docker, banco, migrações e `/peso` | ✅ concluída (aprovada em 03/11/2026) | [etapa-2-banco-docker-peso.md](etapas/etapa-2-banco-docker-peso.md) |
| 3 | `/r` com o Gemini | ✅ concluída (aprovada em 08/11/2026) | [etapa-3-r-gemini.md](etapas/etapa-3-r-gemini.md) · [decisões](etapas/etapa-3-decisoes.md) |
| 4 | Resiliência do Gemini (nova tentativa automática e botão "Tentar novamente") | ✅ concluída (aprovada em 14/12/2026) | [plano](etapas/etapa-4-resiliencia-gemini.md) · [decisões](etapas/etapa-4-decisoes.md) |
| 5 | `/meta` | 🔧 em andamento | [etapa-5-meta.md](etapas/etapa-5-meta.md) |
| 6 | `/dia` | ⬜ | — |
| 7 | Botões de corrigir e apagar | ⬜ | — |
| 8 | `/retro` | ⬜ | — |
| 9 | `/semana` | ⬜ | — |
| 10 | `/exportar` | ⬜ | — |
| 11 | Deploy no servidor | ⬜ | — |

Status: ✅ concluída (usuário testou e aprovou) · 🔧 em andamento · ⏳ próxima · ⬜ não iniciada · ✂️ cortada

### Etapas cortadas

| Etapa antiga | Status | Motivo |
|---|---|---|
| 4 — Base de alimentos (`parser.py`, `alimentos.py`, IA só para alimentos novos) | ✂️ cortada em 10/11/2026 | O modelo da etapa 3 virou o definitivo: o Gemini separa e converte as medidas, inclusive as caseiras, e a base fornece os valores por 100 g ([D-041](decisoes.md#d-041--sem-parser-local-o-gemini-separa-e-converte-a-base-fornece-os-valores)). |

## O que funciona hoje

- Bot e Postgres sobem juntos com `docker compose up -d --build`; banco na porta `127.0.0.1:5433`.
- Migração `001_inicial.sql` aplicada: as 5 tabelas do MVP mais a `schema_versao`.
- `/id` responde em qualquer chat; os demais comandos só nos chats de `ALLOWED_CHAT_IDS`.
- `/peso` registra e consulta pesagens (RN-012), sem botões.
- `/r <descrição>` estima com o Gemini, grava `alimentos`, `refeicoes` e `refeicao_itens` e responde com o total do dia. Todo `/r` chama o Gemini, e alimentos já conhecidos usam os valores por 100 g da base: é o modelo definitivo (D-041).
- Falhas passageiras do Gemini (5xx, 429, tempo esgotado, conexão) ganham novas tentativas automáticas: até 3, com 15 s cada e 40 s no total. Esgotadas, a resposta traz o botão "🔄 Tentar novamente", que só o dono usa, por até 7 dias, e que registra com a data do `/r` original (RN-017, D-045).
- Mensagem sem comando recebe silêncio; o papagaio saiu. Privacidade do bot no grupo em **Enable** (P9).
- Banco fora do ar durante `/r` ou `/peso` responde ao usuário (P8); erro inesperado responde o texto de D-040.
- Testes de banco rodam em Postgres real, no banco separado `kally_teste`.

## Pendências herdadas

Nenhuma. As três ressalvas da etapa 2 (healthcheck do `db`, formato da RN-012 e comando do `psql`) foram resolvidas na T1 da etapa 4 (P13 de [etapa-4-decisoes.md](etapas/etapa-4-decisoes.md)).

## Como atualizar este arquivo

- Ao começar uma etapa: status 🔧 e link para o plano em `Docs/etapas/`.
- Ao ser aprovada pelo usuário: status ✅ com a data, atualizar "O que funciona hoje" e "Etapa atual", e marcar a etapa no roadmap do `README.md`.
- Ressalvas de revisão que ficarem para depois entram em "Pendências herdadas"; ao resolver, remova a linha.
