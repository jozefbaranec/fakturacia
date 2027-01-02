"""The user's own artificial intelligence, asked to read a document or a text into given fields.

Every company connects its own account. The key is kept in data/ai/<slug>.json, outside the database,
exports and e-mail backups. Nothing is sent without a connection and an action of the user."""

from __future__ import annotations

import json
import re
import threading
from abc import ABC, abstractmethod
from base64 import b64encode
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile

import anthropic
import requests

from . import db, tls

TIMEOUT = 120
MAX_TOKENS = 8000  # thinking counts as well
UNEXPECTED = "AI vrátila neočakávanú odpoveď. Skús to znova."
OFFLINE = "Služba AI neodpovedá. Skontroluj internet a skús to neskôr."
BAD_KEY = "Služba AI neprijala API kľúč. Skontroluj, či je skopírovaný celý a stále platí."
BUSY = "Služba AI má priveľa požiadaviek alebo si na jej účte vyčerpal limit či kredit. Skús to neskôr."


class AIError(ValueError):
    pass


class Provider(ABC):
    id: str
    label: str
    company: str
    keys_url: str
    models: dict[str, str]  # the first one is the default

    @abstractmethod
    def check(self, key: str, model: str) -> None:
        """Whether the key may use the model. Costs nothing."""

    @abstractmethod
    def ask(self, key: str, model: str, instructions: str, mime: str, data: bytes, schema: dict) -> dict:
        """An object matching the JSON schema, read from a photo or a PDF. Without data only from the instructions."""


def _rejected(status: int, message: str) -> AIError:
    if status in (401, 403):
        return AIError(BAD_KEY)
    if status == 429:
        return AIError(BUSY)
    if status >= 500:
        return AIError("Služba AI je dočasne nedostupná. Skús to neskôr.")
    return AIError(f"Služba AI odmietla požiadavku: {message[:300]}")


def _object(text: str) -> dict:
    try:
        found = json.loads(text)
    except ValueError:
        raise AIError(UNEXPECTED) from None
    if not isinstance(found, dict):
        raise AIError(UNEXPECTED)
    return found


class Claude(Provider):
    id, label, company = "claude", "Claude", "Anthropic"
    keys_url = "https://platform.claude.com/keys/api-keys"
    models = {"claude-opus-5-6": "Opus 5.6 (najpresnejší)", "claude-sonnet-5-6": "Sonnet 5.6 (polovičná cena)"}

    def _client(self, key: str) -> anthropic.Anthropic:
        return anthropic.Anthropic(api_key=key, base_url="https://api.anthropic.com", timeout=TIMEOUT,
                                   http_client=anthropic.DefaultHttpxClient(verify=tls.context()))

    def _call(self, key: str, action):
        try:
            with self._client(key) as client:
                return action(client)
        except anthropic.APIStatusError as e:
            raise _rejected(e.status_code, e.message) from None
        except anthropic.APIConnectionError:
            raise AIError(OFFLINE) from None

    def check(self, key: str, model: str) -> None:
        self._call(key, lambda client: client.models.retrieve(model))

    def ask(self, key: str, model: str, instructions: str, mime: str, data: bytes, schema: dict) -> dict:
        source = {"type": "base64", "media_type": mime, "data": b64encode(data).decode()}
        file = [{"type": "document" if mime == "application/pdf" else "image", "source": source}] if data else []
        answer = self._call(key, lambda client: client.beta.messages.create(
            model=model, max_tokens=MAX_TOKENS,
            # a request declined by mistake is answered by another Claude model
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "low",  # copying of given values, more thinking only takes longer
                            "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": [*file, {"type": "text", "text": instructions}]}]))
        texts = [block.text for block in answer.content if block.type == "text"]
        if answer.stop_reason != "end_turn" or not texts:
            raise AIError(UNEXPECTED)
        return _object(texts[-1])


class ChatGPT(Provider):
    id, label, company = "openai", "ChatGPT", "OpenAI"
    keys_url = "https://platform.openai.com/api-keys"
    models = {"gpt-6.3-astra": "GPT-6.3 Astra (najpresnejší)", "gpt-6.2-sol": "GPT-6.2 Sol (štvrtinová cena)"}
    base = "https://api.openai.com/v1"

    def _call(self, method: str, path: str, key: str, **kwargs) -> dict:
        try:
            response = requests.request(method, self.base + path, timeout=TIMEOUT, allow_redirects=False,
                                        headers={"Authorization": f"Bearer {key}"}, **kwargs)
        except requests.RequestException:
            raise AIError(OFFLINE) from None
        try:
            found = response.json()
        except ValueError:
            found = None
        if response.status_code != 200:
            details = found.get("error") if isinstance(found, dict) else None
            message = details.get("message") if isinstance(details, dict) else ""
            raise _rejected(response.status_code, str(message or f"HTTP {response.status_code}"))
        if not isinstance(found, dict):
            raise AIError(UNEXPECTED)
        return found

    def check(self, key: str, model: str) -> None:
        self._call("GET", f"/models/{model}", key)

    def ask(self, key: str, model: str, instructions: str, mime: str, data: bytes, schema: dict) -> dict:
        url = f"data:{mime};base64,{b64encode(data).decode()}"
        file = {"type": "input_file", "filename": "doklad.pdf", "file_data": url} if mime == "application/pdf" else \
            {"type": "input_image", "image_url": url, "detail": "high"}
        answer = self._call("POST", "/responses", key, json={
            "model": model, "store": False, "max_output_tokens": MAX_TOKENS,
            "input": [{"role": "user", "content": [*([file] if data else []), {"type": "input_text", "text": instructions}]}],
            "text": {"format": {"type": "json_schema", "name": "document", "strict": True, "schema": schema}}})
        try:
            texts = [part["text"] for item in answer["output"] if item["type"] == "message"
                     for part in item["content"] if part["type"] == "output_text"]
        except (KeyError, TypeError):
            raise AIError(UNEXPECTED) from None
        if answer.get("status") != "completed" or not texts:
            raise AIError(UNEXPECTED)
        return _object(texts[-1])


PROVIDERS: dict[str, Provider] = {p.id: p for p in (Claude(), ChatGPT())}


# ---------- stored connection ----------

@dataclass(frozen=True)
class Connection:
    provider_id: str
    model: str
    key: str = field(repr=False)

    @property
    def provider(self) -> Provider:
        return PROVIDERS[self.provider_id]

    def ask(self, instructions: str, mime: str, data: bytes, schema: dict) -> dict:
        return self.provider.ask(self.key, self.model, instructions, mime, data, schema)


_lock = threading.Lock()


def _path(slug: str) -> Path:
    return db.DATA_DIR / "ai" / f"{slug}.json"


def connection(slug: str) -> Connection | None:
    try:
        saved = Connection(**json.loads(_path(slug).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None
    return saved if saved.provider_id in PROVIDERS and saved.model in saved.provider.models else None


def connect(slug: str, choice: str, key: str) -> Connection:
    """choice: <provider>:<model>. An empty key keeps the stored one of the same provider."""
    provider_id, _, model = choice.partition(":")
    if provider_id not in PROVIDERS or model not in PROVIDERS[provider_id].models:
        raise AIError("Vyber službu AI.")
    key, previous = key.strip(), connection(slug)
    if not key and previous and previous.provider_id == provider_id:
        key = previous.key
    if not key:
        raise AIError("Zadaj API kľúč.")
    if not re.fullmatch(r"[!-~]+", key):
        raise AIError("API kľúč obsahuje nepovolené znaky. Skopíruj ho znova celý.")
    PROVIDERS[provider_id].check(key, model)
    saved = Connection(provider_id, model, key)
    path = _path(slug)
    try:
        with _lock:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # a temporary file is readable only by its owner and the rename keeps that
            with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as file:
                temp_path = Path(file.name)
                try:
                    json.dump(asdict(saved), file)
                    file.close()
                    temp_path.replace(path)
                finally:
                    temp_path.unlink(missing_ok=True)
    except OSError as exc:
        raise AIError("Pripojenie AI sa nepodarilo uložiť.") from exc
    return saved


def disconnect(slug: str) -> None:
    with _lock:
        _path(slug).unlink(missing_ok=True)
