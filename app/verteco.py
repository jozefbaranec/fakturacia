"""Verteco: a certified digital postman. https://peppol.verteco.digital/docs/developers

Documents go through SAPI-SK (app/sapi.py). Here are the extensions of Verteco: the state of the
company, a check of an invoice, a search for its recipient and the state of its delivery."""

from __future__ import annotations

from urllib.parse import quote

from .peppol import Delivery, Postman, Status
from .sapi import Access, PeppolError, texts

STATES = {"registered": "active", "pending": "registering", "elsewhere": "elsewhere", "external": "sending",
          "rejected": "rejected"}


class Verteco(Postman):
    guide = "verteco"

    def __init__(self, connector_id: str, environment: str, base: str, test: bool = False):
        self.id, self.label, self.environment, self.base, self.test = connector_id, "Verteco", environment, base, test

    def status(self, access: Access) -> Status:
        """The portal interface takes the key itself, not a token of SAPI-SK."""
        number = _digits(access.participant.partition(":")[2])
        response = self._request("GET", "/api/v1/companies", params={"dic": number},
                                 headers={"Authorization": f"Bearer {access.client_secret}"})
        if response.status_code == 403:
            raise PeppolError("Tento API kľúč nevidí stav firmy. Vytvor vo Verteco kľúč, ktorý nie je obmedzený "
                              "len na odosielanie.", status=403)
        if response.status_code != 200:
            self._answer(response)
        try:
            company = next((c for c in response.json() if _digits(c.get("dic")) == number), None)
            if company is None:
                return Status("missing")
            if company["status"] != "active":
                return Status("unverified")
            # without a state in the network register (the test environment) the company just works
            state = company.get("smpState")
            return Status(STATES.get(state, "unknown") if state else "active", str(company.get("smpHolder") or ""))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise PeppolError("Verteco vrátilo neočakávané údaje o firme.") from None

    def check(self, access: Access, xml: bytes) -> tuple[tuple[str, ...], tuple[str, ...]]:
        answer = self._call("POST", "/sapi/document/validate", access,
                            json={"payload": xml.decode("utf-8"), "payloadFormat": "XML"})
        errors = texts(answer.get("errors"))
        if answer.get("valid") is not True and not errors:
            raise PeppolError("Verteco neprijalo XML, ale neuviedlo dôvod.")
        return errors, texts(answer.get("warnings"))

    def is_registered(self, access: Access, participant: str) -> bool:
        """Verteco allows 40 live searches an hour, then it answers from a daily index."""
        answer = self._call("GET", "/sapi/discovery", access, params={"receiverId": participant})
        if not isinstance(answer.get("registered"), bool):
            raise PeppolError("Verteco vrátilo neočakávanú odpoveď o príjemcovi.")
        return answer["registered"]

    def delivery(self, access: Access, document_id: str) -> Delivery:
        answer = self._call("GET", f"/sapi/document/sent/{quote(document_id, safe='')}", access)
        found = answer.get("document")
        if not isinstance(found, dict) or not isinstance(found.get("status"), str):
            raise PeppolError("Verteco vrátilo neočakávaný stav dokladu.")
        report, reason = found.get("fsReport"), str(found.get("statusReason") or "")
        return Delivery(found["status"], found["status"] == "rejected" and reason == "validation_failed", reason,
                        str(found.get("statusDetail") or ""),
                        str(report.get("state") or "") if isinstance(report, dict) else "",
                        str(found.get("sentAt") or ""), str(found.get("deliveredAt") or ""))

    def _available_until(self, answer: dict) -> str:
        """Unless the company has the archive turned on, the content is wiped, by default after 14 days."""
        metadata = answer.get("metadata")
        retention = metadata.get("retention") if isinstance(metadata, dict) else None
        if not isinstance(retention, dict) or retention.get("mode") != "secure":
            return ""
        return str(retention.get("contentAvailableUntil") or "")


def _digits(text) -> str:
    return "".join(ch for ch in str(text or "") if ch.isdigit())


PRODUCTION = Verteco("verteco", "Ostrá prevádzka", "https://peppol.verteco.digital")
TEST = Verteco("verteco-test", "Testovacia prevádzka", "https://test.peppol.verteco.digital", test=True)
