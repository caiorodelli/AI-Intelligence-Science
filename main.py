import os
import json
import requests
import boto3
from datetime import datetime, timedelta
from boto3.dynamodb.conditions import Key
import pytz

# ── Configurações ──────────────────────────────────────────────────────────────
TELEGRAM_TOKEN    = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID  = os.environ.get("TELEGRAM_CHAT_ID")
DYNAMODB_TABLE    = os.environ.get("DYNAMODB_TABLE_NAME", "Pontual_Tarefas_Dev")
GEMINI_API_KEY    = os.environ.get("GEMINI_API_KEY")

dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
tabela   = dynamodb.Table(DYNAMODB_TABLE)

tz = pytz.timezone("America/Sao_Paulo")


# ══════════════════════════════════════════════════════════════════════════════
# GEMINI
# ══════════════════════════════════════════════════════════════════════════════
def chamar_gemini(prompt: str) -> str:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-2.5-flash:generateContent"
    )
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY,
    }
    body = {"contents": [{"parts": [{"text": prompt}]}]}
    response = requests.post(url, json=body, headers=headers, timeout=45)
    response.raise_for_status()
    data = response.json()
    return data["candidates"][0]["content"]["parts"][0]["text"].strip()


# ══════════════════════════════════════════════════════════════════════════════
# TELEGRAM
# ══════════════════════════════════════════════════════════════════════════════
def enviar_telegram(mensagem: str, chat_id: str = None):
    cid = chat_id or TELEGRAM_CHAT_ID
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    requests.post(
        url,
        json={"chat_id": cid, "text": mensagem, "parse_mode": "Markdown"},
        timeout=10,
    )


# ══════════════════════════════════════════════════════════════════════════════
# DYNAMODB  —  schema
#
#  LISTA NORMAL  →  PK: "tarefa#YYYY-MM-DD"   SK: timestamp ISO
#  LISTA URGENTE →  PK: "urgencia#YYYY-MM-DD" SK: timestamp ISO
#
#  Campos comuns: descricao | status ("pendente" | "concluida") | lista ("normal"|"urgente")
# ══════════════════════════════════════════════════════════════════════════════

def _salvar_item(prefixo: str, descricao: str, lista: str):
    agora = datetime.now(tz)
    tabela.put_item(Item={
        "data":      f"{prefixo}#{agora.strftime('%Y-%m-%d')}",
        "timestamp": agora.isoformat(),
        "descricao": descricao,
        "status":    "pendente",
        "lista":     lista,
    })


def salvar_tarefa(descricao: str):
    _salvar_item("tarefa", descricao, "normal")


def salvar_urgencia(descricao: str):
    _salvar_item("urgencia", descricao, "urgente")


def _buscar_por_prefixo(prefixo: str, dias: int = 30) -> list:
    hoje = datetime.now(tz)
    itens = []
    for i in range(dias):
        dia  = (hoje - timedelta(days=i)).strftime("%Y-%m-%d")
        chave = f"{prefixo}#{dia}"
        resp = tabela.query(KeyConditionExpression=Key("data").eq(chave))
        itens.extend(resp.get("Items", []))
    return itens


def buscar_tarefas_pendentes() -> list:
    todos = _buscar_por_prefixo("tarefa")
    return [t for t in todos if t.get("status") == "pendente"]


def buscar_urgencias_pendentes() -> list:
    todos = _buscar_por_prefixo("urgencia")
    return [t for t in todos if t.get("status") == "pendente"]


def _concluir_item(prefixo: str, timestamp: str) -> str | None:
    hoje = datetime.now(tz)
    for i in range(30):
        dia   = (hoje - timedelta(days=i)).strftime("%Y-%m-%d")
        chave = f"{prefixo}#{dia}"
        resp  = tabela.query(KeyConditionExpression=Key("data").eq(chave))
        for item in resp.get("Items", []):
            if item.get("timestamp") == timestamp:
                tabela.update_item(
                    Key={"data": chave, "timestamp": timestamp},
                    UpdateExpression="SET #s = :s",
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={":s": "concluida"},
                )
                return item.get("descricao", "")
    return None


def concluir_tarefa(timestamp: str) -> str | None:
    return _concluir_item("tarefa", timestamp)


def concluir_urgencia(timestamp: str) -> str | None:
    return _concluir_item("urgencia", timestamp)


def _match_item(itens: list, descricao_aproximada: str) -> dict | None:
    """Encontra o item cuja descrição melhor bate com o texto livre do usuário."""
    palavras = set(descricao_aproximada.lower().split())
    melhor, max_score = None, 0
    for item in itens:
        score = sum(1 for p in palavras if p in item["descricao"].lower())
        if score > max_score:
            max_score, melhor = score, item
    # fallback: último da lista
    return melhor or (itens[-1] if itens else None)


# ══════════════════════════════════════════════════════════════════════════════
# FORMATAÇÃO DE LISTAS
# ══════════════════════════════════════════════════════════════════════════════

def formatar_lista_tarefas(tarefas: list) -> str:
    if not tarefas:
        return "✅ Nenhuma tarefa pendente. Você está em dia!"
    linhas = ["📋 *Suas tarefas pendentes:*\n"]
    for t in tarefas:
        data_curta = t["data"].replace("tarefa#", "")
        linhas.append(f"• {t['descricao']} _(desde {data_curta})_")
    return "\n".join(linhas)


def formatar_lista_urgencias(urgencias: list) -> str:
    if not urgencias:
        return "🟢 Nenhuma urgência pendente!"
    linhas = ["🚨 *URGÊNCIAS PENDENTES:*\n"]
    for u in urgencias:
        data_curta = u["data"].replace("urgencia#", "")
        linhas.append(f"🔴 {u['descricao']} _(desde {data_curta})_")
    return "\n".join(linhas)


# ══════════════════════════════════════════════════════════════════════════════
# EVENTBRIDGE — lembretes automáticos
# ══════════════════════════════════════════════════════════════════════════════

def processar_lembrete(detail_type: str):
    dt = detail_type.lower()

    # ── Lembrete de urgências (a cada 30 min) ─────────────────────────────────
    if "urgencia" in dt or "urgência" in dt:
        urgencias = buscar_urgencias_pendentes()
        if not urgencias:
            return {"statusCode": 200, "body": "Sem urgências"}
        msg = formatar_lista_urgencias(urgencias)
        msg += "\n\n_⏰ Lembrete automático — resolva assim que possível!_"
        enviar_telegram(msg)
        return {"statusCode": 200, "body": "Lembrete de urgências enviado"}

    # ── Lembrete de tarefas normais (ex: 10h e 14h) ───────────────────────────
    if "tarefa" in dt or "lembrete" in dt:
        tarefas = buscar_tarefas_pendentes()
        if not tarefas:
            return {"statusCode": 200, "body": "Sem tarefas pendentes"}
        msg = formatar_lista_tarefas(tarefas)
        msg += "\n\n_⏰ Lembrete automático do dia._"
        enviar_telegram(msg)
        return {"statusCode": 200, "body": "Lembrete de tarefas enviado"}

    return {"statusCode": 200, "body": "detail-type não reconhecido"}


# ══════════════════════════════════════════════════════════════════════════════
# WEBHOOK — mensagem do usuário
# ══════════════════════════════════════════════════════════════════════════════

def processar_mensagem(mensagem_usuario: str, chat_id: str):
    tarefas_pendentes   = buscar_tarefas_pendentes()
    urgencias_pendentes = buscar_urgencias_pendentes()

    resumo_tarefas   = "\n".join(f"- {t['descricao']} (desde {t['data'].replace('tarefa#','')})"   for t in tarefas_pendentes)   or "Nenhuma."
    resumo_urgencias = "\n".join(f"- {u['descricao']} (desde {u['data'].replace('urgencia#','')})" for u in urgencias_pendentes) or "Nenhuma."

    prompt = f"""Você é um assistente pessoal de produtividade. Responda em português, de forma direta.

═══════════════════════════════
TAREFAS NORMAIS PENDENTES:
{resumo_tarefas}

URGÊNCIAS PENDENTES:
{resumo_urgencias}
═══════════════════════════════
MENSAGEM DO USUÁRIO: "{mensagem_usuario}"
═══════════════════════════════

Analise a intenção e retorne EXATAMENTE UM dos formatos abaixo. Nada mais.

1. SALVAR TAREFA NORMAL — guardar lembrete/obrigação sem urgência
   (ex: "lembra de pagar o boleto", "anota: ligar pro médico amanhã"):
{{"acao":"salvar_tarefa","descricao":"<texto limpo da tarefa>"}}

2. SALVAR URGÊNCIA — algo urgente que precisa ser resolvido o quanto antes
   (ex: "urgente: servidor fora do ar", "URGENTE ligar pro cliente agora", "emergência: reunião em 10 min"):
{{"acao":"salvar_urgencia","descricao":"<texto limpo da urgência>"}}

3. CONCLUIR TAREFA NORMAL — usuário concluiu ou quer remover uma tarefa normal
   (ex: "concluí o boleto", "pode tirar o lembrete do médico", "fiz aquela tarefa"):
{{"acao":"concluir_tarefa","descricao_aproximada":"<palavras-chave do que foi mencionado>"}}

4. CONCLUIR URGÊNCIA — usuário resolveu uma urgência
   (ex: "resolvi o servidor", "urgência do cliente concluída"):
{{"acao":"concluir_urgencia","descricao_aproximada":"<palavras-chave>"}}

5. LISTAR TAREFAS — usuário quer ver só a lista de tarefas normais
   (ex: "minhas tarefas", "o que tenho pra fazer?", "lista de tarefas"):
{{"acao":"listar_tarefas"}}

6. LISTAR URGÊNCIAS — usuário quer ver só urgências
   (ex: "minhas urgências", "o que é urgente?"):
{{"acao":"listar_urgencias"}}

7. LISTAR TUDO — usuário quer ver tarefas E urgências juntas
   (ex: "o que tenho pendente?", "me mostra tudo", "resumo"):
{{"acao":"listar_tudo"}}

8. QUALQUER OUTRA MENSAGEM (dúvidas, conversa, elogios):
   Retorne apenas o texto da resposta, sem JSON.

REGRAS CRÍTICAS:
- Retorne SOMENTE o JSON OU SOMENTE o texto. Nunca misture.
- Sem markdown, sem blocos de código, sem texto antes ou depois do JSON.
- Para distinguir tarefa de urgência: palavras como URGENTE, URGÊNCIA, EMERGÊNCIA,
  CRÍTICO, AGORA, IMEDIATO indicam urgência. Ausência delas → tarefa normal.
- Se ambíguo, prefira tarefa normal."""

    resposta = chamar_gemini(prompt)

    # ── Tentar parsear como JSON ───────────────────────────────────────────────
    try:
        texto_limpo = resposta.strip().strip("```json").strip("```").strip()
        dados = json.loads(texto_limpo)
        acao  = dados.get("acao")

        # ── Salvar tarefa normal ───────────────────────────────────────────────
        if acao == "salvar_tarefa":
            descricao = dados.get("descricao", "").strip()
            if not descricao:
                enviar_telegram("❌ Não entendi a tarefa. Pode repetir?", chat_id)
                return
            salvar_tarefa(descricao)
            enviar_telegram(f"📝 Anotado na lista de tarefas:\n*{descricao}*", chat_id)
            return

        # ── Salvar urgência ────────────────────────────────────────────────────
        if acao == "salvar_urgencia":
            descricao = dados.get("descricao", "").strip()
            if not descricao:
                enviar_telegram("❌ Não entendi a urgência. Pode repetir?", chat_id)
                return
            salvar_urgencia(descricao)
            enviar_telegram(
                f"🚨 *URGÊNCIA registrada:*\n{descricao}\n\n"
                "_Vou te lembrar a cada 30 minutos até você resolver!_",
                chat_id,
            )
            return

        # ── Concluir tarefa normal ─────────────────────────────────────────────
        if acao == "concluir_tarefa":
            desc_aprox = dados.get("descricao_aproximada", "")
            encontrada = _match_item(tarefas_pendentes, desc_aprox)
            if not encontrada:
                enviar_telegram("📭 Não encontrei nenhuma tarefa pendente para concluir.", chat_id)
                return
            concluir_tarefa(encontrada["timestamp"])
            enviar_telegram(f"✅ Tarefa concluída:\n*{encontrada['descricao']}*", chat_id)
            return

        # ── Concluir urgência ──────────────────────────────────────────────────
        if acao == "concluir_urgencia":
            desc_aprox = dados.get("descricao_aproximada", "")
            encontrada = _match_item(urgencias_pendentes, desc_aprox)
            if not encontrada:
                enviar_telegram("📭 Não encontrei nenhuma urgência pendente para concluir.", chat_id)
                return
            concluir_urgencia(encontrada["timestamp"])
            enviar_telegram(f"✅ Urgência resolvida:\n*{encontrada['descricao']}*", chat_id)
            return

        # ── Listar tarefas ─────────────────────────────────────────────────────
        if acao == "listar_tarefas":
            enviar_telegram(formatar_lista_tarefas(tarefas_pendentes), chat_id)
            return

        # ── Listar urgências ───────────────────────────────────────────────────
        if acao == "listar_urgencias":
            enviar_telegram(formatar_lista_urgencias(urgencias_pendentes), chat_id)
            return

        # ── Listar tudo ────────────────────────────────────────────────────────
        if acao == "listar_tudo":
            msg = formatar_lista_urgencias(urgencias_pendentes)
            msg += "\n\n"
            msg += formatar_lista_tarefas(tarefas_pendentes)
            enviar_telegram(msg, chat_id)
            return

    except (json.JSONDecodeError, KeyError):
        pass

    # ── Resposta de texto livre ────────────────────────────────────────────────
    enviar_telegram(resposta, chat_id)


# ══════════════════════════════════════════════════════════════════════════════
# HANDLER PRINCIPAL
# ══════════════════════════════════════════════════════════════════════════════

def lambda_handler(event, context):
    # ── EventBridge ───────────────────────────────────────────────────────────
    if event.get("source") == "aws.events":
        detail_type = event.get("detail-type", "")
        return processar_lembrete(detail_type)

    # ── Webhook do Telegram ────────────────────────────────────────────────────
    if "body" in event:
        try:
            body      = json.loads(event["body"]) if isinstance(event["body"], str) else event["body"]
            mensagem  = body.get("message", {})
            texto     = mensagem.get("text", "")
            chat_id   = str(mensagem.get("chat", {}).get("id", ""))

            if texto and chat_id:
                processar_mensagem(texto, chat_id)

            return {"statusCode": 200, "body": "ok"}
        except Exception as e:
            print(f"Erro ao processar webhook: {e}")
            return {"statusCode": 200, "body": "ok"}

    # ── Fallback (teste manual via console) ───────────────────────────────────
    return {"statusCode": 200, "body": "Lambda ok — nenhum evento reconhecido"}
