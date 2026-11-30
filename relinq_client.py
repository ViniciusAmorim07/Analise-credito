import httpx
from core import RELINQ_URL, RELINQ_TOKEN, AppError, as_dict


async def consultar_api_relinq(cpf: str) -> dict:
    if not RELINQ_URL.startswith(("http://", "https://")):
        raise AppError("RELINQ_URL inválida ou não configurada no servidor.", status_code=500)

    if not RELINQ_TOKEN:
        raise AppError("RELINQ_TOKEN não configurado no servidor.", status_code=500)

    headers = {
        "Authorization": f"Bearer {RELINQ_TOKEN}",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }

    url_final = (
        RELINQ_URL.replace("{cpf}", cpf)
        if "{cpf}" in RELINQ_URL
        else f"{RELINQ_URL.rstrip('/')}/{cpf}"
    )

    timeout = httpx.Timeout(240.0, connect=30.0)
    transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0")

    try:
        async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
            response = await client.get(url_final, headers=headers)
    except httpx.TimeoutException as e:
        raise AppError(f"A Relinq demorou demais para responder ({type(e).__name__}).", status_code=504)
    except httpx.RequestError as e:
        raise AppError(f"Falha de rede ao conectar na Relinq ({type(e).__name__}): {e}", status_code=502)

    if response.status_code != 200:
        raise AppError(f"Relinq retornou HTTP {response.status_code}: {response.text[:200]}", status_code=502)

    dados_api = as_dict(response.json())
    if not as_dict(dados_api.get("data")):
        raise AppError("A Relinq não retornou os dados esperados para este CPF.", status_code=502)

    return dados_api