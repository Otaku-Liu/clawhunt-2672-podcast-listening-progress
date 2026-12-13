"""Authentication / identity stub.

INTEGRATION POINT (S2-IAM): this module is a placeholder for the platform
identity service. It trusts gateway-injected headers:

    X-User-Id  - authenticated member id
    X-Org-Id   - organisation (tenant) id, optional
    X-Site-Id  - site id, optional
    Authorization: Bearer <token>  - presence marks a logged-in member

When no user header/token is present the caller is treated as a guest.
Requests from guests are accepted but never persisted (see the progress
router). Replace `get_principal` with real token introspection / JWKS
validation when S2-IAM is available; the router contract does not change.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Header


@dataclass(frozen=True)
class Principal:
    user_id: str | None
    org_id: str
    site_id: str

    @property
    def is_guest(self) -> bool:
        return not self.user_id


def get_principal(
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
    x_org_id: str | None = Header(default=None, alias="X-Org-Id"),
    x_site_id: str | None = Header(default=None, alias="X-Site-Id"),
    authorization: str | None = Header(default=None),
) -> Principal:
    user_id = (x_user_id or "").strip() or None
    if user_id is None and authorization and authorization.lower().startswith("bearer "):
        # Stub only: a real implementation resolves the subject from the token.
        user_id = authorization[7:].strip() or None
    return Principal(
        user_id=user_id,
        org_id=(x_org_id or "").strip(),
        site_id=(x_site_id or "").strip(),
    )
