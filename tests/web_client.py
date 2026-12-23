from fastapi.testclient import TestClient
from lxml import html


class FormClient(TestClient):
    """Submit form requests with the cookie and token issued by the web UI."""

    def __init__(self, app, *, base_url="http://localhost", **kwargs):
        super().__init__(app, base_url=base_url, **kwargs)
        self.form_token = None

    def post(self, url, *, data=None, headers=None, **kwargs):
        if self.form_token is None:
            page = self.get("/firmy")
            page.raise_for_status()
            self.form_token = html.fromstring(page.text).forms[0].fields["_csrf"]
        return super().post(
            url, data={"_csrf": self.form_token, **(data or {})},
            headers={"Origin": str(self.base_url).rstrip("/"), **(headers or {})}, **kwargs,
        )
