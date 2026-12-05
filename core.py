import os
import hmac
import json
import time
import base64
import hashlib
import httpx
from dotenv import load_dotenv
from datetime import datetime, timedelta, timezone

load_dotenv()

CUSTO_UNITARIO_CONSULTA = 10.49
FUSO_BR = timezone(timedelta(hours=-3))

def _limpar_env(chave: str, padrao: str = "") -> str:
    return (os.getenv(chave) or padrao).strip().strip('"').strip("'")


RELINQ_URL = _limpar_env("RELINQ_URL")
RELINQ_TOKEN = _limpar_env("RELINQ_TOKEN")
SUPABASE_URL = _limpar_env("SUPABASE_URL").rstrip("/")
SUPABASE_KEY = _limpar_env("SUPABASE_KEY")
AUTH_SECRET = _limpar_env("AUTH_SECRET", "chave_padrao_trocar_no_render").encode("utf-8")


# ---------------------------------------------------------
# EXCEÇÃO PADRÃO DA APLICAÇÃO (Evita try/except repetido)
# ---------------------------------------------------------
class AppError(Exception):
    def __init__(self, mensagem: str, status_code: int = 400):
        self.mensagem = mensagem
        self.status_code = status_code
        super().__init__(mensagem)


# ---------------------------------------------------------
# SANITIZADORES PREVENTIVOS (Evitam AttributeError/TypeError)
# ---------------------------------------------------------
def as_dict(valor) -> dict:
    return valor if isinstance(valor, dict) else {}


def as_list(valor) -> list:
    return valor if isinstance(valor, list) else []


def as_float(valor) -> float:
    if isinstance(valor, (int, float)):
        return float(valor)
    if isinstance(valor, str):
        limpo = valor.replace("R$", "").strip()
        if "," in limpo and "." in limpo:
            limpo = limpo.replace(".", "").replace(",", ".")
        elif "," in limpo:
            limpo = limpo.replace(",", ".")
        try:
            return float(limpo)
        except ValueError:
            return 0.0
    return 0.0


# ---------------------------------------------------------
# AUTENTICAÇÃO HMAC-SHA256
# ---------------------------------------------------------
def gerar_token_sessao(dados_usuario: dict, validade_horas: int = 12) -> str:
    payload = {
        "login": dados_usuario["login"],
        "nome": dados_usuario["nome"],
        "perfil": dados_usuario.get("perfil", "vendedor"),
        "exp": int(time.time()) + (validade_horas * 3600),
    }
    payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("utf-8")
    assinatura = hmac.new(AUTH_SECRET, payload_b64.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{assinatura}"


def validar_token_sessao(authorization: str | None) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise AppError("Sessão expirada ou não autenticada. Faça login.", status_code=401)

    token = authorization.replace("Bearer ", "").strip()
    try:
        payload_b64, assinatura_recebida = token.split(".")
        assinatura_esperada = hmac.new(AUTH_SECRET, payload_b64.encode("utf-8"), hashlib.sha256).hexdigest()

        if not hmac.compare_digest(assinatura_recebida, assinatura_esperada):
            raise AppError("Token inválido.", status_code=401)

        payload = json.loads(base64.urlsafe_b64decode(payload_b64.encode("utf-8")).decode("utf-8"))
        if payload.get("exp", 0) < int(time.time()):
            raise AppError("Sessão expirada. Faça login novamente.", status_code=401)

        return payload
    except AppError:
        raise
    except Exception:
        raise AppError("Falha na validação do acesso.", status_code=401)


# ---------------------------------------------------------
# CLIENTE CENTRALIZADO DO SUPABASE
# ---------------------------------------------------------
def validar_config_supabase():
    if not SUPABASE_URL.startswith(("http://", "https://")) or not SUPABASE_KEY:
        raise AppError("Banco de dados não configurado corretamente no servidor.", status_code=500)


async def supabase_request(
    metodo: str,
    tabela: str,
    params: dict | None = None,
    json_body: dict | None = None,
    prefer: str | None = None,
) -> list | dict:
    validar_config_supabase()
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer

    url = f"{SUPABASE_URL}/rest/v1/{tabela}"
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.request(metodo, url, headers=headers, params=params, json=json_body)

    if resp.status_code not in (200, 201, 204):
        raise AppError(f"Erro ao comunicar com o banco ({resp.status_code}).", status_code=500)

    return resp.json() if resp.content else []

async def obter_saldo_diario(usuario_login: str, perfil: str = "vendedor") -> dict:
    usuarios = await supabase_request(
        "GET",
        "usuarios",
        params={"login": f"eq.{usuario_login}", "select": "limite_diario_brl", "limit": "1"},
    )
    limite_raw = usuarios[0].get("limite_diario_brl") if usuarios else None

    # Se não houver limite definido (ex: admin), retorna ilimitado
    if limite_raw is None:
        return {
            "ilimitado": True,
            "limite_diario": 0.0,
            "gasto_hoje": 0.0,
            "saldo_restante": 0.0,
        }

    limite_diario = as_float(limite_raw)

    # Início do dia atual no horário de Brasília convertido para UTC
    inicio_dia_br = datetime.now(FUSO_BR).replace(hour=0, minute=0, second=0, microsecond=0)
    inicio_dia_utc = inicio_dia_br.astimezone(timezone.utc).isoformat()

    # Busca apenas consultas pagas hoje (ignora BLOQUEIO_60D_CACHE e ERRO_RELINQ)
    logs_hoje = await supabase_request(
        "GET",
        "logs_consultas",
        params={
            "usuario_login": f"eq.{usuario_login}",
            "consultado_em": f"gte.{inicio_dia_utc}",
            "select": "origem,status_processamento,custo_consulta",
        },
    )

    gasto_hoje = 0.0
    for item in logs_hoje:
        origem = item.get("origem")
        status_proc = item.get("status_processamento")
        # Conta consultas concluídas na Relinq e reservas em andamento na fila
        if origem == "API_RELINQ":
            gasto_hoje += as_float(item.get("custo_consulta") or CUSTO_UNITARIO_CONSULTA)
        elif origem == "FILA_RELINQ" and status_proc == "PROCESSANDO":
            gasto_hoje += CUSTO_UNITARIO_CONSULTA

    saldo_restante = max(0.0, round(limite_diario - gasto_hoje, 2))
    return {
        "ilimitado": False,
        "limite_diario": round(limite_diario, 2),
        "gasto_hoje": round(gasto_hoje, 2),
        "saldo_restante": saldo_restante,
    }