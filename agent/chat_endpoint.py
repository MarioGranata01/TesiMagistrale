import json
import platform
from dataclasses import dataclass
from time import perf_counter
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


SENTIMENT_LABELS = ("positiva", "negativa", "neutra")
SENTIMENT_INSTRUCTIONS = (
    "Classifica il sentiment complessivo del testo. "
    "Rispondi con una sola parola: positiva, negativa oppure neutra."
)


@dataclass(frozen=True)
class ChatReply:
    content: str
    latency_ms: float
    endpoint: str
    model: str | None
    response_id: str | None


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, status, message, headers, url):
        return None


def _optional_text(response: dict, key: str) -> str | None:
    value = response.get(key)
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ValueError(f"Il campo {key} della risposta deve essere testuale.")
    return value


def chat_target(base_url: str) -> tuple[str, str]:
    server = urlsplit(base_url)
    host = server.hostname
    # Accessing port also validates that it is numeric and within range.
    _ = server.port
    if not host or server.scheme not in ("http", "https") or server.username is not None or server.query or server.fragment:
        raise ValueError("L'indirizzo del server deve essere un URL HTTP o HTTPS senza credenziali, query o frammenti.")
    node = (platform.node() or host) if host in ("localhost", "127.0.0.1", "::1") else host
    return base_url.rstrip("/") + "/v1/chat/completions", node


def complete_chat(
    endpoint: str,
    model: str,
    instructions: str,
    text: str,
    *,
    max_tokens: int = 32,
    timeout: float = 30,
    response_schema: dict | None = None,
) -> ChatReply:
    url = urlsplit(endpoint)
    if url.scheme not in {"http", "https"} or not url.hostname or url.fragment:
        raise ValueError("L'endpoint deve essere un URL HTTP o HTTPS senza frammento.")

    payload = {
        "model": model,
        "temperature": 0,
        "stream": False,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": text},
        ],
    }
    if response_schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "classification", "strict": True, "schema": response_schema},
        }
    request = Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    opener = build_opener(ProxyHandler({}), _NoRedirects())
    started = perf_counter()
    with opener.open(request, timeout=timeout) as response:
        actual_endpoint = response.geturl()
        if actual_endpoint != endpoint:
            raise ValueError("L'endpoint della risposta non coincide con quello richiesto.")
        body = response.read()
        latency_ms = (perf_counter() - started) * 1000

    data = json.loads(body)
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("La risposta del server non contiene una classificazione.") from error
    if not isinstance(content, str):
        raise ValueError("Il contenuto della risposta deve essere testuale.")
    return ChatReply(
        content=content,
        latency_ms=latency_ms,
        endpoint=actual_endpoint,
        model=_optional_text(data, "model"),
        response_id=_optional_text(data, "id"),
    )
