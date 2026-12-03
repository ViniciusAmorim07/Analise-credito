import unicodedata
from datetime import datetime
from core import as_dict, as_list, as_float


def normalizar_texto(texto) -> str:
    nfkd = unicodedata.normalize("NFKD", str(texto or ""))
    sem_acento = "".join(c for c in nfkd if not unicodedata.combining(c))
    return sem_acento.upper().strip()


def formatar_moeda_brl(valor) -> str:
    numero = as_float(valor)
    return f"R$ {numero:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def parse_data_flexivel(data_str: str):
    if not data_str:
        return None
    limpa = str(data_str).strip()
    if "T" in limpa:
        limpa = limpa.split("T")[0]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y"):
        try:
            return datetime.strptime(limpa, fmt)
        except ValueError:
            continue
    return None


def calcular_idade_divida(data_str: str) -> int:
    data_obj = parse_data_flexivel(data_str)
    return (datetime.now() - data_obj).days if data_obj else 0


def extrair_idade_cliente(dados_data: dict, cpf_consultado: str = "") -> int | None:
    chaves_nasc = ("dataNascimento", "dtNascimento", "nascimento", "data_nascimento")
    crednet = as_dict(dados_data.get("crednet"))
    consulta_credito = as_dict(crednet.get("consultaCredito"))

    blocos_cadastrais = [
        dados_data,
        as_dict(dados_data.get("identificacao")),
        as_dict(dados_data.get("dadosCadastrais")),
        as_dict(dados_data.get("cadastral")),
        as_dict(dados_data.get("pessoa")),
        crednet,
        consulta_credito,
        as_dict(consulta_credito.get("identificacao")),
        as_dict(consulta_credito.get("dadosCadastrais")),
        as_dict(consulta_credito.get("cadastral")),
        as_dict(consulta_credito.get("pessoa")),
    ]

    data_nasc = None
    for bloco in blocos_cadastrais:
        for chave in chaves_nasc:
            if bloco.get(chave):
                data_nasc = parse_data_flexivel(str(bloco[chave]))
                if data_nasc:
                    break
        if data_nasc:
            break

    if not data_nasc:
        def buscar_recursivo(obj):
            if isinstance(obj, dict):
                doc = "".join(filter(str.isdigit, str(obj.get("cpf") or "")))
                if doc and cpf_consultado and doc != cpf_consultado:
                    return None
                for chave in chaves_nasc:
                    if obj.get(chave):
                        dt = parse_data_flexivel(str(obj[chave]))
                        if dt:
                            return dt
                for k, v in obj.items():
                    if k == "partes":
                        continue
                    encontrado = buscar_recursivo(v)
                    if encontrado:
                        return encontrado
            elif isinstance(obj, list):
                for item in obj:
                    encontrado = buscar_recursivo(item)
                    if encontrado:
                        return encontrado
            return None

        data_nasc = buscar_recursivo(dados_data)

    if not data_nasc:
        return None

    hoje = datetime.now()
    idade = hoje.year - data_nasc.year - ((hoje.month, hoje.day) < (data_nasc.month, data_nasc.day))
    return idade if 0 <= idade <= 120 else None

def extrair_texto_campo(obj, chave: str, padrao: str = "") -> str:
    if isinstance(obj, dict):
        return str(obj.get(chave) or padrao)
    if isinstance(obj, str):
        return obj
    return padrao

def extrair_processos_unicos(dados_data: dict) -> list:
    processos = []
    vistos = set()

    def varrer(obj, caminho=""):
        if isinstance(obj, dict):
            if "crednet" in caminho:
                return

            num_unico = obj.get("numeroProcessoUnico") or obj.get("numeroProcesso")
            tem_metadados = any(k in obj for k in ("assuntosCNJ", "classeProcessual", "statusPj", "area"))

            if num_unico and tem_metadados:
                chave_id = str(num_unico).strip()
                if chave_id not in vistos:
                    vistos.add(chave_id)
                    processos.append(obj)
                return

            for k, v in obj.items():
                varrer(v, f"{caminho}.{k}")

        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                varrer(item, f"{caminho}[{idx}]")

    varrer(dados_data)
    return processos


def classificar_processo_criminal(proc: dict) -> dict:
    proc = as_dict(proc)
    if not proc:
        return {"ignorar": True}

    infos_parte = as_list(proc.get("informacoesPartePessoaConsultada"))
    tipos_parte = [normalizar_texto(t) for t in as_list(proc.get("tipoPartePessoaConsultada")) if isinstance(t, str)]

    polos_passivos = {
        "PASSIVO", "REU", "INDICIADO", "INVESTIGADO",
        "DENUNCIADO", "ACUSADO", "AUTOR DO FATO", "FLAGRANTEADO",
    }
    eh_passivo = False
    eh_vitima_ou_outro = False

    for info in infos_parte:
        if isinstance(info, dict):
            polo = normalizar_texto(info.get("polo", ""))
            tipo = normalizar_texto(info.get("tipo", ""))
        elif isinstance(info, str):
            polo = tipo = normalizar_texto(info)
        else:
            continue

        if polo == "PASSIVO" or tipo in polos_passivos:
            eh_passivo = True
        elif polo == "ATIVO" or tipo in {"VITIMA", "TESTEMUNHA", "OFENDIDO", "NOTICIANTE"}:
            eh_vitima_ou_outro = True

    if not eh_passivo and any(t in polos_passivos for t in tipos_parte):
        eh_passivo = True

    if not eh_passivo and eh_vitima_ou_outro:
        return {"ignorar": True}

    assuntos = as_list(proc.get("assuntosCNJ"))
    titulos_assuntos = []
    codigos_assuntos = set()
    assunto_principal = None

    for a in assuntos:
        if isinstance(a, dict):
            titulo = a.get("titulo")
            if titulo:
                titulos_assuntos.append(normalizar_texto(titulo))
                if a.get("principal") and not assunto_principal:
                    assunto_principal = str(titulo)
            if a.get("codigo"):
                codigos_assuntos.add(str(a.get("codigo")).strip())
        elif isinstance(a, str) and a.strip():
            titulos_assuntos.append(normalizar_texto(a))
            if not assunto_principal:
                assunto_principal = a.strip()

    classe_raw = extrair_texto_campo(proc.get("classeProcessual"), "nome")
    orgao_raw = extrair_texto_campo(proc.get("orgaoJulgador"), "nome")

    if not assunto_principal:
        if assuntos and isinstance(assuntos[0], dict) and assuntos[0].get("titulo"):
            assunto_principal = str(assuntos[0]["titulo"])
        elif assuntos and isinstance(assuntos[0], str):
            assunto_principal = assuntos[0]
        else:
            assunto_principal = classe_raw or "Assunto não especificado"

    classe_nome = normalizar_texto(classe_raw)
    orgao_julgador = normalizar_texto(orgao_raw)
    texto_assuntos = " | ".join(titulos_assuntos) if titulos_assuntos else normalizar_texto(assunto_principal)
    base_completa = f"{texto_assuntos} {classe_nome} {orgao_julgador}"

    termos_pessoa = [
        "CONTRA A PESSOA", "HOMICIDIO", "FEMINICIDIO", "LESAO CORPORAL",
        "AMEACA", "CALUNIA", "INJURIA", "DIFAMACAO", "SEQUESTRO",
        "CARCERE PRIVADO", "VIOLENCIA DOMESTICA", "MAUS TRATOS", "ABORTO", "INFANTICIDIO",
    ]
    termos_patrimonio = [
        "CONTRA O PATRIMONIO", "ROUBO", "FURTO", "ESTELIONATO",
        "APROPRIACAO INDEBITA", "RECEPTACAO", "EXTORSAO", "DANO",
    ]

    if "3369" in codigos_assuntos or any(t in texto_assuntos for t in termos_pessoa):
        natureza = "Contra a Pessoa"
    elif "3415" in codigos_assuntos or any(t in texto_assuntos for t in termos_patrimonio):
        natureza = "Contra o Patrimônio"
    else:
        natureza = "Outros Bens Jurídicos"

    elemento_subjetivo = "Culposo" if "CULPOS" in base_completa else "Doloso"
    modalidade = "Qualificado" if "QUALIFICAD" in base_completa else "Simples"

    crimes_imperdoaveis = [
        "HOMICIDIO", "FEMINICIDIO", "LATROCINIO", "SEQUESTRO", "CARCERE PRIVADO",
        "EXTORSAO MEDIANTE SEQUESTRO", "LESAO CORPORAL GRAVE", "LESAO CORPORAL GRAVISSIMA",
        "ESTUPRO", "ROUBO", "FURTO", "ESTELIONATO", "APROPRIACAO INDEBITA",
        "RECEPTACAO", "EXTORSAO", "ADULTERACAO DE SINAL IDENTIFICADOR",
        "TRAFICO DE DROGAS", "ORGANIZACAO CRIMINOSA", "ASSOCIACAO CRIMINOSA",
        "PORTE ILEGAL DE ARMA", "POSSE IRREGULAR DE ARMA",
    ]

    eh_crime_imperdoavel = (
        (elemento_subjetivo == "Doloso" and any(c in texto_assuntos for c in crimes_imperdoaveis))
        or modalidade == "Qualificado"
    )

    eh_lei_9099 = not eh_crime_imperdoavel and (
        "JUIZADO ESPECIAL" in orgao_julgador
        or "JECRIM" in orgao_julgador
        or "TERMO CIRCUNSTANCIADO" in classe_nome
        or "MENOR POTENCIAL OFENSIVO" in base_completa
        or "9.099" in base_completa
        or "9099" in base_completa
    )

    status_proc = normalizar_texto(extrair_texto_campo(proc.get("statusPj"), "statusProcesso"))
    status_obs = normalizar_texto(str(proc.get("statusObservacao") or ""))
    status_unificado = f"{status_proc} {status_obs}".strip()

    termos_encerrado = [
        "EXTINT", "ARQUIVAD", "ENCERRAD", "BAIXAD", "PRESCRIT",
        "ABSOLVID", "CUMPRID", "TRANSITADO EM JULGADO",
    ]
    esta_encerrado = (
        any(t in status_unificado for t in termos_encerrado)
        and "TRAMITACAO" not in status_unificado
    )

    data_ref = parse_data_flexivel(str(proc.get("dataDistribuicao") or proc.get("dataAutuacao") or ""))
    anos_decorridos = round((datetime.now() - data_ref).days / 365.25, 1) if data_ref else 0.0
    mais_de_5_anos = anos_decorridos > 5.0

    if eh_crime_imperdoavel:
        decisao = "REPROVADO"
        if mais_de_5_anos and esta_encerrado:
            motivo_regra = f"Crime grave/imperdoável ({assunto_principal}) — bloqueio mantido mesmo após 5 anos"
        else:
            motivo_regra = f"Crime grave/imperdoável ({assunto_principal}) — reprovação automática"
    elif eh_lei_9099:
        decisao = "APONTAMENTO"
        motivo_regra = f"Infração de menor potencial ofensivo / Lei 9.099 ({assunto_principal}) — apenas apontamento"
    elif mais_de_5_anos and esta_encerrado:
        decisao = "APONTAMENTO"
        motivo_regra = f"Processo encerrado há {anos_decorridos} anos ({assunto_principal}) — sem reprovação automática"
    else:
        decisao = "APONTAMENTO"
        motivo_regra = f"Ocorrência fora da lista de crimes graves ({assunto_principal}) — gerado apontamento para análise"

    return {
        "ignorar": False,
        "assunto": assunto_principal,
        "natureza": natureza,
        "elemento_subjetivo": elemento_subjetivo,
        "modalidade": modalidade,
        "resumo_classificacao": f"{assunto_principal} ({natureza} | {elemento_subjetivo} | {modalidade})",
        "status_processo": status_proc or "EM TRAMITACAO",
        "anos_decorridos": anos_decorridos,
        "decisao": decisao,
        "motivo_regra": motivo_regra,
    }


def analisar_processo_civel(proc: dict, cpf_consultado: str) -> dict:
    proc = as_dict(proc)
    if not proc:
        return {"esta_arquivado": True, "eh_passivo": False, "apontar_alienacao": False, "descricao_alienacao": None}

    status_proc = normalizar_texto(extrair_texto_campo(proc.get("statusPj"), "statusProcesso"))
    status_obs = normalizar_texto(str(proc.get("statusObservacao") or ""))
    status_unificado = f"{status_proc} {status_obs}".strip()

    esta_arquivado = (
        any(t in status_unificado for t in ("ARQUIVAD", "EXTINT", "BAIXAD", "ENCERRAD"))
        and "TRAMITACAO" not in status_unificado
    )

    infos_parte = as_list(proc.get("informacoesPartePessoaConsultada"))
    tipos_parte = [normalizar_texto(t) for t in as_list(proc.get("tipoPartePessoaConsultada")) if isinstance(t, str)]

    polos_passivos = {"PASSIVO", "REU", "EXECUTADO", "REQUERIDO", "DEVEDOR", "DEMANDADO"}
    eh_passivo = False
    eh_somente_ativo = False

    for info in infos_parte:
        if isinstance(info, dict):
            polo = normalizar_texto(info.get("polo", ""))
            tipo = normalizar_texto(info.get("tipo", ""))
        elif isinstance(info, str):
            polo = tipo = normalizar_texto(info)
        else:
            continue

        if polo == "PASSIVO" or tipo in polos_passivos:
            eh_passivo = True
        elif polo == "ATIVO":
            eh_somente_ativo = True

    if not eh_passivo and any(t in polos_passivos for t in tipos_parte):
        eh_passivo = True

    if not eh_passivo and not eh_somente_ativo and not infos_parte and not tipos_parte:
        for parte in as_list(proc.get("partes")):
            if not isinstance(parte, dict):
                continue
            doc_parte = "".join(filter(str.isdigit, str(parte.get("cpf", ""))))
            if doc_parte == cpf_consultado:
                polo_p = normalizar_texto(parte.get("polo", ""))
                tipo_p = normalizar_texto(parte.get("tipo", ""))
                if polo_p == "PASSIVO" or tipo_p in polos_passivos:
                    eh_passivo = True
                elif polo_p == "ATIVO":
                    eh_somente_ativo = True

    assuntos = as_list(proc.get("assuntosCNJ"))
    titulos_assuntos = []
    codigos_assuntos = set()
    assunto_princ = None

    for a in assuntos:
        if isinstance(a, dict):
            titulo = a.get("titulo")
            if titulo:
                titulos_assuntos.append(normalizar_texto(titulo))
                if a.get("principal") and not assunto_princ:
                    assunto_princ = str(titulo)
            if a.get("codigo"):
                codigos_assuntos.add(str(a.get("codigo")).strip())
        elif isinstance(a, str) and a.strip():
            titulos_assuntos.append(normalizar_texto(a))
            if not assunto_princ:
                assunto_princ = a.strip()

    classe_raw = extrair_texto_campo(proc.get("classeProcessual"), "nome")
    classe_nome = normalizar_texto(classe_raw)

    texto_busca = f"{' | '.join(titulos_assuntos)} {classe_nome}"
    tem_termo_alienacao = (
        "ALIENACAO FIDUCIARIA" in texto_busca
        or bool(codigos_assuntos.intersection({"9582", "10435"}))
    )

    data_ref = parse_data_flexivel(str(proc.get("dataDistribuicao") or proc.get("dataAutuacao") or ""))
    anos_decorridos = round((datetime.now() - data_ref).days / 365.25, 1) if data_ref else 0.0
    menos_de_5_anos = anos_decorridos < 5.0

    apontar_alienacao = tem_termo_alienacao and menos_de_5_anos and (eh_passivo or not eh_somente_ativo)

    descricao_alienacao = None
    if apontar_alienacao:
        titulo_final = assunto_princ or classe_raw or "Alienação Fiduciária"
        status_legivel = status_proc or "EM TRAMITACAO"
        descricao_alienacao = (
            f"Alienação Fiduciária (< 5 anos): {titulo_final} "
            f"({anos_decorridos} anos • {status_legivel})"
        )

    return {
        "esta_arquivado": esta_arquivado,
        "eh_passivo": eh_passivo,
        "apontar_alienacao": apontar_alienacao,
        "descricao_alienacao": descricao_alienacao,
    }


def processar_parecer_completo(dados_api: dict, cpf: str, nome_usuario: str) -> dict:
    data = as_dict(dados_api.get("data"))
    crednet = as_dict(data.get("crednet"))
    consulta_credito = as_dict(crednet.get("consultaCredito"))
    resumo = as_dict(consulta_credito.get("resumoConsulta"))

    # 1. Extração e pontuação financeira
    score_obj = as_dict(consulta_credito.get("score"))
    score = as_float(score_obj.get("score"))

    pendencias_obj = as_dict(resumo.get("pendenciasFinanceiras"))
    total_pendencias = as_float(pendencias_obj.get("valorTotal"))

    qtd_dividas_locadora = 0
    dividas_locadora_lista = []
    palavras_locadora = [
        "LOCAC", "LOCADOR", "ALUG", "RENT A CAR", "RENTACAR", "FROTAS", "MOBILIDADE",
        "MOTTU", "LOCALIZA", "MOVIDA", "UNIDAS", "VAMOS", "TURBI", "KAVAK",
        "VOU DE MOTO", "VOUDEMOTO", "RAPI", "LEVE MOTOS", "MOTO FACIL", "MOTOFACIL",
        "LOCA SIM", "LOCASIM", "LOCA9", "MOTOCA", "HERTZ", "AVIS", "BUDGET", "SX LOC",
    ]
    divida_nu = 0.0

    for p in as_list(consulta_credito.get("pendenciasFinanceiras")):
        if not isinstance(p, dict):
            continue

        informante_original = str(p.get("informante") or "Empresa não informada").strip()
        informante = normalizar_texto(informante_original)
        tipo = normalizar_texto(str(p.get("tipoPendencia") or ""))
        valor = as_float(p.get("valor") or p.get("valorPendencia"))

        if any(palavra in informante or palavra in tipo for palavra in palavras_locadora):
            qtd_dividas_locadora += 1
            dividas_locadora_lista.append(f"{informante_original} ({formatar_moeda_brl(valor)})")

        if any(nu in informante for nu in ("NU ", "NUBANK", "NU PAGAMENTOS", "NU FINANCEIRA")):
            divida_nu += valor

    teve_atraso_aluguel = qtd_dividas_locadora > 0
    atraso_aluguel_texto = " | ".join(dividas_locadora_lista) if dividas_locadora_lista else "Não"

    lista_protestos = [p for p in as_list(consulta_credito.get("protestos")) if isinstance(p, dict)]
    qtd_protestos = len(lista_protestos)
    valor_protestos = sum(as_float(p.get("valor")) for p in lista_protestos)

    pontos = 0.0
    if score > 500:
        pontos += 2
    elif score >= 351:
        pontos += 1

    if qtd_dividas_locadora == 0:
        pontos += 3

    if total_pendencias <= 3144.96:
        pontos += 2
    elif total_pendencias <= 3500.00:
        pontos += 1

    if divida_nu <= 107.40:
        pontos += 1
    elif divida_nu <= 500.00:
        pontos += 0.5

    if qtd_protestos == 0:
        pontos += 1
    elif qtd_protestos == 1:
        dias_protesto = calcular_idade_divida(str(lista_protestos[0].get("data") or ""))
        if dias_protesto > 365:
            pontos += 0.5

    if total_pendencias > 0:
        perc_protesto = (valor_protestos / total_pendencias) * 100
    else:
        perc_protesto = 100.0 if valor_protestos > 0 else 0.0

    if perc_protesto < 25.0:
        pontos += 1
    elif perc_protesto <= 35.0:
        pontos += 0.5

    idade_cliente = extrair_idade_cliente(data, cpf)
    if idade_cliente is not None and idade_cliente < 23:
        pontos -= 1.0
    pontos = round(pontos, 2)
    reprovacao_locadora = qtd_dividas_locadora > 1
    status_financeiro = "REPROVADO" if (reprovacao_locadora or pontos < 5.0) else "APROVADO"

    reprovacao_locadora = qtd_dividas_locadora > 1
    status_financeiro = "REPROVADO" if (reprovacao_locadora or pontos < 5.0) else "APROVADO"

    # 2. Análise judicial e antecedentes criminais
    todos_processos = extrair_processos_unicos(data)
    processos_civeis_ativos = []
    analises_criminais = []
    apontamentos_alienacao = []
    tem_polo_passivo_civel = False

    for proc in todos_processos:
        if not isinstance(proc, dict):
            continue
        area = normalizar_texto(str(proc.get("area") or ""))
        ramo = normalizar_texto(extrair_texto_campo(proc.get("statusPj"), "ramoDireito"))
        eh_criminal = "CRIMINAL" in area or "PENAL" in ramo

        if eh_criminal:
            resultado_crim = classificar_processo_criminal(proc)
            if not resultado_crim.get("ignorar"):
                analises_criminais.append(resultado_crim)
        else:
            resultado_civel = analisar_processo_civel(proc, cpf)
            if not resultado_civel["esta_arquivado"]:
                processos_civeis_ativos.append(proc)
                if resultado_civel["eh_passivo"]:
                    tem_polo_passivo_civel = True

            if resultado_civel["apontar_alienacao"] and resultado_civel["descricao_alienacao"]:
                apontamentos_alienacao.append(resultado_civel["descricao_alienacao"])

    reprovados_criminais = [c for c in analises_criminais if c["decisao"] == "REPROVADO"]
    apontamentos_criminais = [c for c in analises_criminais if c["decisao"] == "APONTAMENTO"]

    status_judicial = "REPROVADO" if reprovados_criminais else "APROVADO"

    todos_apontamentos = [c["motivo_regra"] for c in apontamentos_criminais] + apontamentos_alienacao
    if processos_civeis_ativos:
        todos_apontamentos.append(f"Processos cíveis ativos: {len(processos_civeis_ativos)} registro(s)")

    alienacao_texto = (
        f"Sim ({len(apontamentos_alienacao)} registro(s) < 5 anos)"
        if apontamentos_alienacao
        else "Não"
    )

    qtd_total_processos = len(processos_civeis_ativos) + len(analises_criminais)

    if reprovados_criminais:
        tem_criminal_texto = f"SIM ({len(reprovados_criminais)} Reprovado)"
    elif apontamentos_criminais:
        tem_criminal_texto = f"SIM ({len(apontamentos_criminais)} Apontamento)"
    else:
        tem_criminal_texto = "Não"

    if analises_criminais:
        mais_grave = reprovados_criminais[0] if reprovados_criminais else apontamentos_criminais[0]
        tempo_criminal_texto = f"{mais_grave['anos_decorridos']} anos ({mais_grave['status_processo']})"
        crimes_unicos = list(dict.fromkeys(c["assunto"] for c in analises_criminais if c.get("assunto")))
        tipos_processos_texto = ", ".join(crimes_unicos) if crimes_unicos else "Criminal"
    else:
        tempo_criminal_texto = "N/A"
        tipos_processos_texto = "Nenhum"

    polaridade = (
        "Passivo (Réu)"
        if (analises_criminais or tem_polo_passivo_civel)
        else ("Ativo" if processos_civeis_ativos else "Nenhum")
    )

    # 3. Parecer consolidado
    status_geral = (
        "REPROVADO"
        if (status_financeiro == "REPROVADO" or status_judicial == "REPROVADO")
        else "APROVADO"
    )

    return {
        "status_geral": status_geral,
        "consultado_por": nome_usuario,
        "bloqueio_60_dias": {
            "ativo": False,
            "mensagem": "Consulta nova realizada na base Relinq.",
        },
        "serasa": {
            "status": status_financeiro,
            "pontuacao_total": pontos,
            "detalhes": {
                "score": int(score) if score.is_integer() else score,
                "atraso_aluguel": atraso_aluguel_texto,
                "divida_nu_financeira": round(divida_nu, 2),
                "qtd_protestos": qtd_protestos,
                "total_pendencias": round(total_pendencias, 2),
            },
        },
        "detetive": {
            "status": status_judicial,
            "detalhes": {
                "qtd_processos": qtd_total_processos,
                "tipos_processos": tipos_processos_texto,
                "polaridade_processual": polaridade,
                "alienacao_fiduciaria": alienacao_texto,
                "debitos_aluguel": f"Sim ({qtd_dividas_locadora} registros)" if teve_atraso_aluguel else "Não",
                "tem_processo_criminal": tem_criminal_texto,
                "tempo_processo_criminal": tempo_criminal_texto,
                "apontamentos_judiciais": todos_apontamentos,
                "classificacao_criminal": analises_criminais,
            },
        },
    }