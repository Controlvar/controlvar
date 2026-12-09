"""SSOConfig model — stores SSO/SAML and OIDC provider configuration per organization.

An OIDC configuration's client secret is stored encrypted.
"""

import enum
import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import Boolean, Column, DateTime, Index, String, Text, UniqueConstraint
from sqlalchemy import Enum as SQLAEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.sql import func

from backend.app.core.database_config import get_schema_name
from backend.app.models.base import Base
from modules.backend.app.core.sso_secret import seal, stored_secret


class SSOProviderType(str, enum.Enum):
    SAML = "saml"
    GOOGLE = "google"
    GITHUB = "github"
    MICROSOFT = "microsoft"
    OKTA = "okta"
    AZURE_AD = "azure_ad"
    ONELOGIN = "onelogin"


class SSOConfig(Base):
    """SSO configuration for an organization (SAML 2.0 or OIDC/OAuth2)."""

    __tablename__ = "sso_configs"
    __table_args__ = (
        Index("ix_sso_configs_org_domain", "org_domain"),
        Index("ix_sso_configs_provider_type", "provider_type"),
        UniqueConstraint("org_domain", name="uq_sso_configs_org_domain"),
        {"schema": get_schema_name()},
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # Organization info
    org_name = Column(String(255), nullable=False)
    org_domain = Column(String(255), nullable=False)  # e.g. "acme.com"

    # Provider type
    provider_type = Column(SQLAEnum(SSOProviderType), nullable=False)

    # Common fields (used for both SAML and OIDC)
    # For SAML: entity_id = SP/IdP entity ID
    # For OIDC: entity_id = client_id
    entity_id = Column(String(1024), nullable=True)

    # For SAML: IdP SSO URL
    # For OIDC: issuer URL / authorization endpoint base
    sso_url = Column(String(2048), nullable=True)

    # SAML-specific fields
    x509_certificate = Column(Text, nullable=True)  # IdP signing certificate (PEM)

    # OIDC-specific fields. The client secret is stored encrypted, in
    # ``client_secret_ciphertext`` below
    # (``modules/backend/app/core/sso_secret.py``); read and written through
    # the ``client_secret`` property. This release leaves the
    # ``client_secret`` column NULL on every write: only the previous release,
    # serving beside this one during an upgrade, puts a value there, and the
    # next update of the configuration through ``sso_service`` moves it.
    client_secret_plaintext = Column("client_secret", String(1024), nullable=True)

    # Role mapping: {"admin-group": "ADMIN", "dev-group": "DEVELOPER"}
    role_mapping = Column(JSONB, nullable=True, default={})

    # Behavior
    is_enforced = Column(
        Boolean, default=False, nullable=False
    )  # Stored only: nothing reads it, so password sign-in is not blocked (#504)
    is_active = Column(Boolean, default=True, nullable=False)

    # Timestamps
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # The client secret, encrypted. Declared last, where
    # ``modules_0007_sso_client_secret`` adds it, so that a table built from
    # this model and a migrated one have their columns in the same order.
    client_secret_ciphertext = Column(Text, nullable=True)

    @property
    def client_secret(self) -> Optional[str]:
        """The OIDC client secret, or None.

        Raises ``SSOSecretUnreadable`` when the stored value cannot be opened
        with the current ``SECRET_KEY``.
        """
        return stored_secret(
            self.client_secret_plaintext, self.client_secret_ciphertext
        )

    @client_secret.setter
    def client_secret(self, value: Optional[str]) -> None:
        """Stores *value* encrypted; None or an empty value stores nothing.

        The ``client_secret`` column is written NULL every time, whatever this
        session last loaded: the previous release may have put a value there
        since, and this save replaces it.
        """
        self.client_secret_plaintext = None
        flag_modified(self, "client_secret_plaintext")
        self.client_secret_ciphertext = seal(value) if value else None

    def to_dict(self) -> Dict[str, Any]:
        """Every column as ``Base.to_dict`` gives it, except the two that hold
        the client secret: neither the secret nor its token is in the result."""
        result: Dict[str, Any] = {}
        for column in self.__table__.columns:
            if column.name in ("client_secret", "client_secret_ciphertext"):
                continue
            value = getattr(self, column.name)
            if isinstance(value, datetime):
                value = value.isoformat()
            elif isinstance(value, uuid.UUID):
                value = str(value)
            result[column.name] = value
        return result

    def __repr__(self) -> str:
        return f"<SSOConfig org={self.org_name!r} provider={self.provider_type}>"
