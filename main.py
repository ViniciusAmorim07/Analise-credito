from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Body, Header, BackgroundTasks, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from core import (
    AppError,
    CUSTO_UNITARIO_CONSULTA,
    gerar_token_sessao,
    validar_token_sessao,
    supabase_request,
    obter_saldo_diario,
)
from relinq_client import consultar_api_relinq
from motor_analise import processar_parecer_completo

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.mensagem})


# ---------------------------------------------------------
# 1. LOGIN
# ---------------------------------------------------------
@app.post("/login/")
async def login_endpoint(dados: dict = Body(...)):
    login_input = str(dados.get("login", "")).strip().lower()
    senha_input = str(dados.get("senha", "")).strip()

    if not login_input or not senha_input:
        raise AppError("Informe login e senha.", status_code=400)

    usuarios = await supabase_request(
        "GET",
        "usuarios",
        params={"login": f"eq.{login_input}", "select": "id,nome,login,senha,perfil,ativo"},
    )

    if not usuarios:
        raise AppError("Login ou senha incorretos.", status_code=401)

    user = usuarios[0]
    if not user.get("ativo"):
        raise AppError("Usuário bloqueado. Contate o administrador.", status_code=403)

    if user.get("senha") != senha_input:
        raise AppError("Login ou senha incorretos.", status_code=401)

    saldo_inicial = await obter_saldo_diario(user["login"], user.get("perfil", "vendedor"))
    return {
    "token": gerar_token_sessao(user),
    "usuario": {
        "nome": user["nome"],
        "login": user["login"],
        "perfil": user.get("perfil", "vendedor"),
    },
    "saldo": saldo_inicial,
}

@app.get("/saldo/")
async def consultar_saldo_endpoint(authorization: str | None = Header(default=None)):
    usuario = validar_token_sessao(authorization)
    return await obter_saldo_diario(usuario["login"], usuario.get("perfil", "vendedor"))


# ---------------------------------------------------------
# 2. AUDITORIA DE LOGS (APENAS ADMIN)
# ---------------------------------------------------------
@app.get("/logs/")
async def listar_logs_endpoint(authorization: str | None = Header(default=None)):
    usuario = validar_token_sessao(authorization)
    if usuario.get("perfil") != "admin":
        raise AppError("Acesso restrito ao administrador.", status_code=403)

    logs = await supabase_request(
        "GET",
        "logs_consultas",
        params={
            "origem": "in.(API_RELINQ,BLOQUEIO_60D_CACHE)",
            "select": "id,usuario_login,usuario_nome,cpf_consultado,status_geral,pontuacao_financeira,custo_consulta,origem,consultado_em",
            "order": "consultado_em.desc",
            "limit": "300",
        },
    )

    consultas_pagas = [l for l in logs if l.get("origem") == "API_RELINQ"]
    consultas_bloqueadas = [l for l in logs if l.get("origem") == "BLOQUEIO_60D_CACHE"]
    total_gasto = round(sum(float(item.get("custo_consulta") or 0.0) for item in logs), 2)
    total_economizado = round(len(consultas_bloqueadas) * 10.49, 2)

    return {
        "total_consultas_pagas": len(consultas_pagas),
        "total_bloqueios_60d": len(consultas_bloqueadas),
        "custo_total_brl": total_gasto,
        "economia_total_brl": total_economizado,
        "logs": logs,
    }


# ---------------------------------------------------------
# 3. TAREFA EM SEGUNDO PLANO (EVITA CORTE DE 100s DO RENDER)
# ---------------------------------------------------------
async def executar_consulta_em_segundo_plano(registro_id: int, cpf: str, nome_usuario: str):
    try:
        dados_api = await consultar_api_relinq(cpf)
        parecer = processar_parecer_completo(dados_api, cpf, nome_usuario)

        await supabase_request(
            "PATCH",
            "logs_consultas",
            params={"id": f"eq.{registro_id}"},
            json_body={
                "status_geral": parecer["status_geral"],
                "pontuacao_financeira": parecer["serasa"]["pontuacao_total"],
                "custo_consulta": 10.49,
                "origem": "API_RELINQ",
                "resultado_json": parecer,
                "status_processamento": "CONCLUIDO",
                "erro_detalhe": None,
            },
        )
    except AppError as exc:
        await supabase_request(
            "PATCH",
            "logs_consultas",
            params={"id": f"eq.{registro_id}"},
            json_body={
                "status_geral": "ERRO",
                "origem": "ERRO_RELINQ",
                "status_processamento": "ERRO",
                "erro_detalhe": exc.mensagem,
            },
        )
    except Exception as exc:
        await supabase_request(
            "PATCH",
            "logs_consultas",
            params={"id": f"eq.{registro_id}"},
            json_body={
                "status_geral": "ERRO",
                "origem": "ERRO_RELINQ",
                "status_processamento": "ERRO",
                "erro_detalhe": f"Erro inesperado no processamento ({type(exc).__name__}): {exc}",
            },
        )


# ---------------------------------------------------------
# 4. INICIAR CONSULTA DE CPF (< 1 SEGUNDO)
# ---------------------------------------------------------
@app.post("/analisar-cpf/")
async def analisar_cpf_endpoint(
    background_tasks: BackgroundTasks,
    dados: dict = Body(...),
    authorization: str | None = Header(default=None),
):
    usuario_logado = validar_token_sessao(authorization)
    cpf = "".join(filter(str.isdigit, str(dados.get("cpf", ""))))

    if len(cpf) != 11:
        return {"erro": "CPF inválido. Informe 11 dígitos."}

    # A) Verifica cache de 60 dias (devolve na hora sem gastar saldo)
    limite_60d = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    cache = await supabase_request(
        "GET",
        "logs_consultas",
        params={
            "cpf_consultado": f"eq.{cpf}",
            "origem": "eq.API_RELINQ",
            "consultado_em": f"gte.{limite_60d}",
            "select": "id,usuario_nome,status_geral,pontuacao_financeira,consultado_em,resultado_json",
            "order": "consultado_em.desc",
            "limit": "1",
        },
    )

    if cache:
        anterior = cache[0]
        dt_orig = datetime.fromisoformat(str(anterior["consultado_em"]).replace("Z", "+00:00"))
        dias_restantes = max(1, 60 - (datetime.now(timezone.utc) - dt_orig).days)
        data_br = dt_orig.astimezone(timezone(timedelta(hours=-3))).strftime("%d/%m/%Y às %H:%M")

        await supabase_request(
            "POST",
            "logs_consultas",
            json_body={
                "usuario_login": usuario_logado["login"],
                "usuario_nome": usuario_logado["nome"],
                "cpf_consultado": cpf,
                "status_geral": anterior.get("status_geral", "N/A"),
                "pontuacao_financeira": float(anterior.get("pontuacao_financeira") or 0.0),
                "custo_consulta": 0.00,
                "origem": "BLOQUEIO_60D_CACHE",
                "resultado_json": None,
                "status_processamento": "CONCLUIDO",
            },
        )

        resultado_salvo = anterior.get("resultado_json") or {}
        if resultado_salvo:
            resultado_salvo["status"] = "CONCLUIDO"
            resultado_salvo["consultado_por"] = usuario_logado["nome"]
            resultado_salvo["saldo"] = await obter_saldo_diario(usuario_logado["login"], usuario_logado.get("perfil", "vendedor"))
            resultado_salvo["bloqueio_60_dias"] = {
                "ativo": True,
                "mensagem": (
                    f"Nova consulta na Relinq bloqueada (regra de 60 dias). "
                    f"Exibindo análise realizada em {data_br} por {anterior['usuario_nome']}. "
                    f"Liberação para nova consulta em {dias_restantes} dia(s)."
                ),
                "data_original": data_br,
                "consultado_por_original": anterior["usuario_nome"],
                "dias_restantes": dias_restantes,
                "economia_brl": 10.49,
                
            }
            return resultado_salvo

    # B) Trava FinOps: se este CPF já está na fila há menos de 5 min, não cobra duas vezes
    limite_5m = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    em_andamento = await supabase_request(
        "GET",
        "logs_consultas",
        params={
            "cpf_consultado": f"eq.{cpf}",
            "status_processamento": "eq.PROCESSANDO",
            "consultado_em": f"gte.{limite_5m}",
            "select": "id",
            "limit": "1",
        },
    )

    if em_andamento:
        return {"status": "PROCESSANDO", "cpf": cpf}

    saldo_atual = await obter_saldo_diario(usuario_logado["login"], usuario_logado.get("perfil", "vendedor"))
    if not saldo_atual["ilimitado"] and saldo_atual["saldo_restante"] < CUSTO_UNITARIO_CONSULTA:
        return {
        "erro": (
            f"Saldo diário insuficiente (R$ {saldo_atual['saldo_restante']:.2f} restante). "
            "Consultas repetidas dentro de 60 dias continuam liberadas."
        ),
        "saldo": saldo_atual,
    }

    # C) Abre protocolo na fila e dispara em segundo plano
    criado = await supabase_request(
        "POST",
        "logs_consultas",
        prefer="return=representation",
        json_body={
            "usuario_login": usuario_logado["login"],
            "usuario_nome": usuario_logado["nome"],
            "cpf_consultado": cpf,
            "status_geral": "PROCESSANDO",
            "pontuacao_financeira": 0.0,
            "custo_consulta": 0.00,
            "origem": "FILA_RELINQ",
            "resultado_json": None,
            "status_processamento": "PROCESSANDO",
        },
    )

    registro_id = criado[0]["id"]
    background_tasks.add_task(
        executar_consulta_em_segundo_plano,
        registro_id,
        cpf,
        usuario_logado["nome"],
    )
    saldo_pos_reserva = await obter_saldo_diario(usuario_logado["login"], usuario_logado.get("perfil", "vendedor"))
    return {"status": "PROCESSANDO", "cpf": cpf, "cpf": cpf, "saldo": saldo_pos_reserva}


# ---------------------------------------------------------
# 5. VERIFICAÇÃO DE STATUS (CHAMADA LEVE A CADA 4 SEGUNDOS)
# ---------------------------------------------------------
@app.get("/status-cpf/{cpf}")
async def status_cpf_endpoint(cpf: str, authorization: str | None = Header(default=None)):
    usuario = validar_token_sessao(authorization)
    cpf_limpo = "".join(filter(str.isdigit, cpf))

    registros = await supabase_request(
        "GET",
        "logs_consultas",
        params={
            "cpf_consultado": f"eq.{cpf_limpo}",
            "select": "status_processamento,erro_detalhe,resultado_json,consultado_em",
            "order": "consultado_em.desc",
            "limit": "1",
        },
    )

    if not registros:
        return {"status": "ERRO", "erro": "Nenhuma consulta encontrada para este CPF."}

    ultimo = registros[0]
    status_proc = ultimo.get("status_processamento") or "CONCLUIDO"

    if status_proc == "CONCLUIDO":
        saldo_atualizado = await obter_saldo_diario(usuario["login"], usuario.get("perfil", "vendedor"))
        resultado = ultimo.get("resultado_json") or {}
        return {"status": "CONCLUIDO", "saldo": saldo_atualizado, **resultado}

    if status_proc == "ERRO":
        saldo_atualizado = await obter_saldo_diario(usuario["login"], usuario.get("perfil", "vendedor"))
        return {
            "status": "ERRO",
            "erro": ultimo.get("erro_detalhe") or "Falha ao consultar a Relinq.",
            "saldo": saldo_atualizado,
        }

    dt_criado = datetime.fromisoformat(str(ultimo["consultado_em"]).replace("Z", "+00:00"))
    if (datetime.now(timezone.utc) - dt_criado) > timedelta(minutes=5):
        return {"status": "ERRO", "erro": "A Relinq excedeu o limite de 5 minutos sem resposta."}

    return {"status": "PROCESSANDO"}