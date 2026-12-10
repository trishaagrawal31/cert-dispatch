from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import Request, urlopen


CANVA_API_URL = "https://api.canva.com/rest/v1"
CANVA_AUTH_URL = "https://www.canva.com/api/oauth/authorize"
CANVA_TOKEN_URL = f"{CANVA_API_URL}/oauth/token"
CANVA_SCOPES = (
    "design:content:read",
    "design:content:write",
    "design:meta:read",
    "asset:read",
    "asset:write",
)
DEFAULT_REDIRECT_URI = "http://127.0.0.1:8765/callback"
POLL_INTERVAL_SECONDS = 2
JOB_TIMEOUT_SECONDS = 180
MIN_EXPORT_INTERVAL_SECONDS = 3.1
TEXT_FIELDS = ("STUDENT_NAME",)


def _read_json_response(response: Any) -> dict[str, Any]:
    return json.loads(response.read().decode("utf-8"))


def _send_json_request(
    url: str,
    method: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    request_body = json.dumps(body).encode("utf-8") if body is not None else None
    request = Request(url, data=request_body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=30) as response:
            return _read_json_response(response)
    except HTTPError as error:
        details = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Canva request {method} {url} failed with HTTP {error.code}: {details}"
        ) from error


class CanvaClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        token_path: Path,
        redirect_uri: str = DEFAULT_REDIRECT_URI,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.token_path = token_path
        self.redirect_uri = redirect_uri
        self._token: dict[str, Any] | None = None
        self._last_export_request_at = 0.0

    @classmethod
    def from_environment(cls) -> CanvaClient:
        client_id = os.getenv("CANVA_CLIENT_ID", "").strip()
        client_secret = os.getenv("CANVA_CLIENT_SECRET", "").strip()
        if not client_id or not client_secret:
            raise ValueError(
                "Set CANVA_CLIENT_ID and CANVA_CLIENT_SECRET in .env before using a Canva design."
            )
        token_path = Path(os.getenv("CANVA_TOKEN_JSON") or "canva-token.json").expanduser()
        redirect_uri = (os.getenv("CANVA_REDIRECT_URI") or DEFAULT_REDIRECT_URI).strip()
        return cls(client_id, client_secret, token_path, redirect_uri)

    def _token_request(self, payload: dict[str, str]) -> dict[str, Any]:
        basic_token = base64.b64encode(
            f"{self.client_id}:{self.client_secret}".encode("utf-8")
        ).decode("ascii")
        return self._send_token_form(payload, basic_token)

    def _send_token_form(
        self,
        payload: dict[str, str],
        basic_token: str,
    ) -> dict[str, Any]:
        request = Request(
            CANVA_TOKEN_URL,
            data=urlencode(payload).encode("ascii"),
            headers={
                "Authorization": f"Basic {basic_token}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=30) as response:
                return _read_json_response(response)
        except HTTPError as error:
            details = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Canva OAuth token request failed with HTTP {error.code}: {details}"
            ) from error

    def _store_token(
        self,
        response: dict[str, Any],
        previous_refresh_token: str = "",
    ) -> dict[str, Any]:
        access_token = response.get("access_token")
        if not access_token:
            raise RuntimeError("Canva OAuth response did not contain an access token.")
        refresh_token = response.get("refresh_token") or previous_refresh_token
        if not refresh_token:
            raise RuntimeError("Canva OAuth response did not contain a refresh token.")
        try:
            expires_in = int(response["expires_in"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError("Canva OAuth response had no valid token expiry.") from error

        token = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": time.time() + expires_in,
            "scope": response.get("scope", ""),
        }
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_path.write_text(json.dumps(token, indent=2), encoding="utf-8")
        self._token = token
        return token

    def _get_access_token(self) -> str:
        token = self._token
        if token is None and self.token_path.is_file():
            token = json.loads(self.token_path.read_text(encoding="utf-8"))
            self._token = token

        if token and token.get("access_token") and token.get("expires_at", 0) > time.time() + 60:
            return str(token["access_token"])

        if token and token.get("refresh_token"):
            refreshed = self._token_request(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": str(token["refresh_token"]),
                }
            )
            token = self._store_token(refreshed, str(token["refresh_token"]))
            return str(token["access_token"])

        return self._authorize()

    def _authorize(self) -> str:
        redirect = urlsplit(self.redirect_uri)
        if (
            redirect.scheme != "http"
            or redirect.hostname not in {"127.0.0.1", "localhost"}
            or redirect.port is None
            or not redirect.path
            or redirect.query
            or redirect.fragment
        ):
            raise ValueError(
                "CANVA_REDIRECT_URI must be a loopback URL such as "
                f"{DEFAULT_REDIRECT_URI}, registered exactly in the Canva Developer Portal."
            )

        code_verifier = secrets.token_urlsafe(64)
        code_challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        state = secrets.token_urlsafe(32)
        callback: dict[str, str] = {}
        callback_path = redirect.path

        class CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parsed = urlsplit(self.path)
                if parsed.path != callback_path:
                    self.send_error(404)
                    return
                values = parse_qs(parsed.query)
                callback.update({key: value[0] for key, value in values.items() if value})
                page = (
                    "<!doctype html><title>Canva authorization</title>"
                    "<p>Canva authorization received. You can close this tab.</p>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, format: str, *args: Any) -> None:
                del format, args

        server = HTTPServer(("127.0.0.1", redirect.port), CallbackHandler)
        authorization_url = CANVA_AUTH_URL + "?" + urlencode(
            {
                "client_id": self.client_id,
                "response_type": "code",
                "scope": " ".join(CANVA_SCOPES),
                "redirect_uri": self.redirect_uri,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                "state": state,
            }
        )
        print("Opening Canva authorization in your browser...")
        if not webbrowser.open(authorization_url):
            print(f"Open this URL to authorize Canva:\n{authorization_url}")
        deadline = time.monotonic() + 300
        try:
            while not callback and time.monotonic() < deadline:
                server.timeout = max(0, deadline - time.monotonic())
                server.handle_request()
        finally:
            server.server_close()

        if not callback:
            raise TimeoutError("Timed out waiting for Canva authorization.")
        if callback.get("error"):
            description = callback.get("error_description", callback["error"])
            raise RuntimeError(f"Canva authorization failed: {description}")
        if not hmac.compare_digest(callback.get("state", ""), state):
            raise RuntimeError("Canva authorization state did not match; no token was saved.")
        code = callback.get("code")
        if not code:
            raise RuntimeError("Canva authorization callback did not contain a code.")

        response = self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": code_verifier,
                "redirect_uri": self.redirect_uri,
            }
        )
        token = self._store_token(response)
        return str(token["access_token"])

    def _api_request(
        self,
        access_token: str,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {access_token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        return _send_json_request(
            f"{CANVA_API_URL}/{path.lstrip('/')}",
            method,
            headers=headers,
            body=body,
        )

    def upload_image_asset(self, png_bytes: bytes, name: str) -> str:
        access_token = self._get_access_token()
        metadata = json.dumps(
            {"name_base64": base64.b64encode(name.encode("utf-8")).decode("ascii")}
        )
        request = Request(
            f"{CANVA_API_URL}/asset-uploads",
            data=png_bytes,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/octet-stream",
                "Asset-Upload-Metadata": metadata,
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=30) as response:
                upload = _read_json_response(response)
        except HTTPError as error:
            details = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Canva image asset upload failed with HTTP {error.code}: {details}"
            ) from error

        job = upload.get("job")
        if not isinstance(job, dict) or not job.get("id"):
            raise RuntimeError("Canva did not return an ID for its image asset upload job.")
        return self._poll_asset_upload(access_token, str(job["id"]))

    def _poll_asset_upload(self, access_token: str, job_id: str) -> str:
        deadline = time.monotonic() + JOB_TIMEOUT_SECONDS
        delay = 1.0
        while True:
            response = self._api_request(
                access_token,
                "GET",
                f"asset-uploads/{quote(job_id, safe='')}",
            )
            job = response.get("job")
            if not isinstance(job, dict):
                raise RuntimeError("Canva image asset upload response did not contain a job.")
            status = job.get("status")
            if status == "success":
                result = job.get("result")
                asset = result.get("asset") if isinstance(result, dict) else None
                asset_id = asset.get("id") if isinstance(asset, dict) else None
                if not asset_id:
                    raise RuntimeError(
                        "Canva image asset upload succeeded without returning an asset ID."
                    )
                return str(asset_id)
            if status == "failed":
                error = job.get("error", {})
                detail = error.get("message", "Canva reported that the image upload failed.")
                raise RuntimeError(f"Canva image asset upload failed: {detail}")
            if status != "in_progress":
                raise RuntimeError(
                    f"Canva image asset upload returned an unknown status: {status!r}."
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for Canva image asset upload.")
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 10.0)

    def _poll_job(
        self,
        access_token: str,
        endpoint: str,
        job_id: str,
        job_type: str,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + JOB_TIMEOUT_SECONDS
        while True:
            response = self._api_request(
                access_token,
                "GET",
                f"{endpoint}/{quote(job_id, safe='')}",
            )
            job = response.get("job")
            if not isinstance(job, dict):
                raise RuntimeError(f"Canva {job_type} response did not contain a job.")
            status = job.get("status")
            if status == "success":
                return job
            if status == "failed":
                error = job.get("error", {})
                detail = error.get("message", "Canva reported that the job failed.")
                raise RuntimeError(f"Canva {job_type} failed: {detail}")
            if status != "in_progress":
                raise RuntimeError(f"Canva {job_type} returned an unknown status: {status!r}.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for Canva {job_type} job {job_id}.")
            time.sleep(min(POLL_INTERVAL_SECONDS, remaining))

    def validate_design_template(self, design_id: str) -> set[str]:
        access_token = self._get_access_token()
        response = self._api_request(
            access_token,
            "GET",
            f"designs/{quote(design_id, safe='')}/dataset",
        )
        dataset = response.get("dataset")
        if not isinstance(dataset, dict):
            raise RuntimeError("Canva returned no autofill dataset for this design.")
        invalid_fields = [
            field
            for field in TEXT_FIELDS
            if not isinstance(dataset.get(field), dict)
            or dataset[field].get("type") != "text"
        ]
        if invalid_fields:
            found = ", ".join(sorted(dataset)) or "(none)"
            missing = ", ".join(invalid_fields)
            raise ValueError(
                f"Canva design must have text data fields named {missing}. "
                f"Fields reported by Canva: {found}. In the design, use Apps > Bulk Create > "
                "Labels to add the required fields."
            )
        supported_fields = {"STUDENT_NAME"}
        credential_id_field = dataset.get("CREDENTIAL_ID")
        if (
            isinstance(credential_id_field, dict)
            and credential_id_field.get("type") == "text"
        ):
            supported_fields.add("CREDENTIAL_ID")
        qr_code_field = dataset.get("QR_CODE")
        if isinstance(qr_code_field, dict) and qr_code_field.get("type") == "image":
            supported_fields.add("QR_CODE")
        return supported_fields

    @staticmethod
    def _is_unknown_field_error(error: RuntimeError, field: str) -> bool:
        message = str(error).casefold()
        unknown_field_phrases = (
            "unknown field",
            "unsupported field",
            "invalid field",
            "field does not exist",
            "unrecognized field",
        )
        return (
            "http 400" in message
            and field.casefold() in message
            and any(phrase in message for phrase in unknown_field_phrases)
        )

    def export_design_to_pdf(
        self,
        design_id: str,
        student_name: str,
        output: Path,
        *,
        credential_id: str = "",
        qr_asset_id: str = "",
    ) -> bool:
        access_token = self._get_access_token()
        autofill_body = {
            "type": "create_from_design",
            "design_id": design_id,
            "data": {"STUDENT_NAME": {"type": "text", "text": student_name}},
        }
        if credential_id:
            autofill_body["data"]["CREDENTIAL_ID"] = {
                "type": "text",
                "text": credential_id,
            }
        if qr_asset_id:
            autofill_body["data"]["QR_CODE"] = {
                "type": "image",
                "asset_id": qr_asset_id,
            }
        native_qr_used = bool(qr_asset_id)
        while True:
            try:
                autofill = self._api_request(
                    access_token,
                    "POST",
                    "autofills",
                    autofill_body,
                )
                break
            except RuntimeError as error:
                if credential_id and self._is_unknown_field_error(error, "CREDENTIAL_ID"):
                    print(
                        "Canva rejected the CREDENTIAL_ID field; continuing without printing "
                        "the ID in the design. The QR and Sheet still contain the credential ID."
                    )
                    autofill_body["data"].pop("CREDENTIAL_ID")
                    credential_id = ""
                    continue
                if qr_asset_id and self._is_unknown_field_error(error, "QR_CODE"):
                    print(
                        "Canva rejected the QR_CODE field; the exported PDF will be stamped "
                        "with the QR instead."
                    )
                    autofill_body["data"].pop("QR_CODE")
                    qr_asset_id = ""
                    native_qr_used = False
                    continue
                raise
        autofill_job = autofill.get("job")
        if not isinstance(autofill_job, dict) or not autofill_job.get("id"):
            raise RuntimeError("Canva did not return an ID for its design autofill job.")
        generated = self._poll_job(
            access_token,
            "autofills",
            str(autofill_job["id"]),
            "design autofill",
        )
        generated_design = generated.get("result", {}).get("design", {})
        generated_design_id = generated_design.get("id")
        if not generated_design_id:
            raise RuntimeError("Canva autofill completed without returning a generated design.")

        remaining = MIN_EXPORT_INTERVAL_SECONDS - (
            time.monotonic() - self._last_export_request_at
        )
        if remaining > 0:
            time.sleep(remaining)
        self._last_export_request_at = time.monotonic()
        export = self._api_request(
            access_token,
            "POST",
            "exports",
            {
                "design_id": generated_design_id,
                "format": {"type": "pdf", "pages": [1]},
            },
        )
        export_job = export.get("job")
        if not isinstance(export_job, dict) or not export_job.get("id"):
            raise RuntimeError("Canva did not return an ID for its PDF export job.")
        completed_export = self._poll_job(
            access_token,
            "exports",
            str(export_job["id"]),
            "PDF export",
        )
        urls = completed_export.get("urls")
        if not isinstance(urls, list) or not urls:
            raise RuntimeError("Canva completed the PDF export without a download URL.")
        if len(urls) != 1:
            raise RuntimeError(
                "Canva returned multiple PDF files; use a single-page design for certificates."
            )

        request = Request(str(urls[0]), headers={"Accept": "application/pdf"})
        try:
            with urlopen(request, timeout=60) as response:
                pdf_bytes = response.read()
        except HTTPError as error:
            details = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Canva PDF download failed with HTTP {error.code}: {details}"
            ) from error
        if not pdf_bytes.startswith(b"%PDF-"):
            raise RuntimeError("Canva's export download did not contain a valid PDF.")
        output.write_bytes(pdf_bytes)
        return native_qr_used
