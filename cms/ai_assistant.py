"""Integração entre o CMS e o serviço de IA generativa do Google Gemini."""

import json
import os

from dotenv import load_dotenv
from google import genai
from google.genai import types
from google.genai._interactions import APIError as GeminiAPIError

load_dotenv()

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_FALLBACK_MODELS = (
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
)


class GeminiUnavailableError(Exception):
    """Indica que não foi possível obter uma resposta do serviço Gemini."""


class GeminiResponseError(Exception):
    """Indica que o Gemini retornou conteúdo fora do formato esperado."""


def _configured_models():
    primary = os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
    configured_fallbacks = os.getenv("GEMINI_FALLBACK_MODELS", "").strip()
    if configured_fallbacks:
        fallbacks = [
            model.strip()
            for model in configured_fallbacks.split(",")
            if model.strip()
        ]
    else:
        legacy_fallback = os.getenv("GEMINI_FALLBACK_MODEL", "").strip()
        fallbacks = (
            [legacy_fallback] if legacy_fallback else list(DEFAULT_GEMINI_FALLBACK_MODELS)
        )

    models = [primary, *fallbacks]
    return list(dict.fromkeys(model for model in models if model))


def _validate_response(response_text):
    try:
        result = json.loads(response_text)
    except (TypeError, json.JSONDecodeError) as error:
        raise GeminiResponseError(
            "O assistente retornou uma resposta que não pôde ser interpretada."
        ) from error

    if not isinstance(result, dict):
        raise GeminiResponseError("A resposta do assistente veio em formato inválido.")

    title = result.get("titulo_sugerido")
    sutian = result.get("sutian_sugerido")
    concepts = result.get("conceitos_encontrados")
    justifications = result.get("justificativas")
    concept_mentions = result.get("ocorrencias_conceitos")
    if (
        not isinstance(title, str)
        or not isinstance(sutian, str)
        or not isinstance(concepts, list)
        or not all(isinstance(concept, str) for concept in concepts)
        or not isinstance(justifications, dict)
        or not all(
            isinstance(concept, str) and isinstance(reason, str)
            for concept, reason in justifications.items()
        )
        or not isinstance(concept_mentions, list)
        or not all(
            isinstance(mention, dict)
            and isinstance(mention.get("conceito"), str)
            and isinstance(mention.get("trecho"), str)
            for mention in concept_mentions
        )
    ):
        raise GeminiResponseError("A resposta do assistente veio em formato inválido.")

    return result


def analisar_artigo_com_ia(
    texto_artigo,
    conceitos_ontologia,
    hierarquia_ontologia=None,
):
    """
    Pede ao Gemini sugestões editoriais e conceitos relacionados ao artigo.

    Esta função apenas devolve sugestões: não salva o artigo nem suas anotações.
    """
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise GeminiUnavailableError(
            "O assistente de IA não está configurado neste servidor."
        )

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=20000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )

    prompt = f"""
    Você é um assistente especialista em redação jornalística e Web Semântica.
    Analise o texto a seguir e cruze as informações com a lista de conceitos ontológicos fornecida.
    CONCEITOS DISPONÍVEIS NA ONTOLOGIA:
    {json.dumps(conceitos_ontologia, ensure_ascii=False)}

    RELAÇÕES DIRETAS DE PARENTESCO ENTRE CONCEITOS:
    {json.dumps(hierarquia_ontologia or [], ensure_ascii=False)}

    TEXTO DO ARTIGO:
    {texto_artigo}

    TAREFAS:
    1. Sugira um Título atraente e um Sutian (subtítulo resumido).
    2. Identifique quais conceitos da lista acima estão presentes ou implícitos no texto.
       Considere também as relações de parentesco fornecidas. Retorne o nome
       exatamente como aparece na lista; não invente sinônimos.
    3. Para cada conceito identificado, explique brevemente a justificativa.
    4. Para cada conceito, identifique todas as ocorrências relevantes no texto.
       Em "trecho", copie literalmente uma passagem contínua que preserve contexto suficiente
       para entender o sentido, sem tags HTML.
       Se o conceito for apenas implícito e não houver trecho literal, use uma string vazia.
       Em "conceito", use exatamente o nome retornado em "conceitos_encontrados".

    Responda EXCLUSIVAMENTE em formato JSON com a seguinte estrutura:
    {{
        "titulo_sugerido": "...",
        "sutian_sugerido": "...",
        "conceitos_encontrados": ["Conceito1", "Conceito2"],
        "justificativas": {{
            "Conceito1": "Motivo..."
        }},
        "ocorrencias_conceitos": [
            {{"conceito": "Conceito1", "trecho": "trecho literal do texto"}}
        ]
    }}
    """

    last_error = None
    response = None
    models = _configured_models()
    for model_name in models:
        try:
            response = client.interactions.create(
                model=model_name,
                input=prompt,
                api_version="v1beta",
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": {
                        "type": "object",
                        "properties": {
                            "titulo_sugerido": {"type": "string"},
                            "sutian_sugerido": {"type": "string"},
                            "conceitos_encontrados": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "justificativas": {
                                "type": "object",
                                "additionalProperties": {"type": "string"},
                            },
                            "ocorrencias_conceitos": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "conceito": {"type": "string"},
                                        "trecho": {"type": "string"},
                                    },
                                    "required": ["conceito", "trecho"],
                                    "additionalProperties": False,
                                },
                            },
                        },
                        "required": [
                            "titulo_sugerido",
                            "sutian_sugerido",
                            "conceitos_encontrados",
                            "justificativas",
                            "ocorrencias_conceitos",
                        ],
                        "additionalProperties": False,
                    },
                },
            )
            break
        except GeminiAPIError as error:
            last_error = error

    if response is None:
        raise GeminiUnavailableError(
            "O serviço do assistente de IA está temporariamente indisponível."
        ) from last_error

    response_text = getattr(response, "output_text", None)
    if not response_text:
        raise GeminiResponseError("O assistente retornou uma resposta vazia.")

    return _validate_response(response_text)
