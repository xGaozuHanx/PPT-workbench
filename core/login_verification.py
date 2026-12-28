"""Observe the browser's login verification responses without resending them."""

import re
from urllib.parse import urljoin, urlparse


class LoginVerificationError(RuntimeError):
    status = "认证失败"


class MFAFormSubmissionError(LoginVerificationError):
    pass


class LoginVerificationObserver:
    PATHS = {
        "/api/accounts/password/verify": "password",
        "/api/accounts/mfa/verify": "mfa",
    }

    def __init__(self, page, *, chatgpt_base_url="https://chatgpt.com"):
        self.page = page
        self.chatgpt_base_url = chatgpt_base_url
        self.web_callback_confirmed = False
        self.web_callback_status = None
        self.generations = {"password": 0, "mfa": 0}
        self.outcomes = {}
        self.error_codes = {}
        self.started = set()
        self.pending = {}
        self.listeners = []

    def __enter__(self):
        if callable(getattr(self.page, "on", None)):
            for event, callback in (
                ("request", self._on_request),
                ("response", self._on_response),
                ("requestfailed", self._on_failed),
            ):
                self.page.on(event, callback)
                self.listeners.append((event, callback))
        return self

    def __exit__(self, *_args):
        for event, callback in self.listeners:
            try:
                self.page.remove_listener(event, callback)
            except Exception:
                pass
        self.pending.clear()

    def begin(self, step):
        self.generations[step] += 1
        self.outcomes.pop(step, None)
        self.error_codes.pop(step, None)
        self.started.discard(step)

    def request_started(self, step):
        return step in self.started

    def outcome(self, step):
        return self.outcomes.get(step)

    def detail(self, step):
        status = self.outcome(step)
        text = f"HTTP {status}" if status else "未收到成功的校验结果"
        if step in self.error_codes:
            text += f"，error={self.error_codes[step]}"
        return text

    def _on_request(self, request):
        parsed = urlparse(request.url)
        if parsed.hostname != "auth.openai.com" or request.method != "POST":
            return
        step = self.PATHS.get(parsed.path)
        if step:
            self.pending[request] = (step, self.generations[step])
            self.started.add(step)

    def _record(self, request, status):
        attempt = self.pending.pop(request, None)
        if attempt is not None:
            step, generation = attempt
            if generation == self.generations[step]:
                self.outcomes[step] = status
                return step
        return None

    def _on_response(self, response):
        parsed = urlparse(str(getattr(response, "url", "") or ""))
        expected = urlparse(self.chatgpt_base_url)
        if (
            (parsed.scheme, parsed.netloc) == (expected.scheme, expected.netloc)
            and parsed.path == "/api/auth/callback/openai"
        ):
            self.web_callback_status = response.status
            # The real ChatGPT callback sets the web session and redirects to the
            # application. Do not read tokens or issue another Session request.
            location = str(response.headers.get("location") or "")
            target = urlparse(urljoin(response.url, location))
            if (
                location
                and 300 <= response.status < 400
                and (target.scheme, target.netloc) == (expected.scheme, expected.netloc)
                and target.path == "/"
                and not target.query
                and not target.fragment
            ):
                self.web_callback_confirmed = True
        code = None
        if response.request in self.pending and response.status >= 400:
            try:
                payload = response.json()
                error = payload.get("error") if isinstance(payload, dict) else None
                code = error.get("code") if isinstance(error, dict) else None
                # Store an error category only; never messages, bodies, or credentials.
                if not (isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+", code) and len(code) <= 64):
                    code = None
            except Exception:
                pass
        step = self._record(response.request, response.status)
        if step is not None and code:
            self.error_codes[step] = code

    def _on_failed(self, request):
        self._record(request, 0)
