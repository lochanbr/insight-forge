import asyncio
import unittest
from unittest.mock import Mock, patch

import jwt
from fastapi import HTTPException
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials

from auth import require_authenticated_user, verify_clerk_token
from main import app


class AuthenticationTests(unittest.TestCase):
    def test_valid_clerk_token_returns_the_user_id(self) -> None:
        signing_key = Mock(key="public-key")
        jwks_client = Mock()
        jwks_client.get_signing_key_from_jwt.return_value = signing_key
        claims = {
            "sub": "user_123",
            "iss": "https://clerk.example",
            "azp": "https://insight.example",
        }

        with patch("auth.jwt.decode", return_value=claims):
            user_id = verify_clerk_token(
                "session-token",
                jwks_client=jwks_client,
                issuer="https://clerk.example",
                authorized_parties={"https://insight.example"},
            )

        self.assertEqual(user_id, "user_123")

    def test_token_from_unapproved_origin_is_rejected(self) -> None:
        jwks_client = Mock()
        jwks_client.get_signing_key_from_jwt.return_value = Mock(key="public-key")
        claims = {
            "sub": "user_123",
            "iss": "https://clerk.example",
            "azp": "https://other.example",
        }

        with patch("auth.jwt.decode", return_value=claims):
            with self.assertRaises(HTTPException) as raised:
                verify_clerk_token(
                    "session-token",
                    jwks_client=jwks_client,
                    issuer="https://clerk.example",
                    authorized_parties={"https://insight.example"},
                )

        self.assertEqual(raised.exception.status_code, 401)

    def test_invalid_signature_is_rejected(self) -> None:
        jwks_client = Mock()
        jwks_client.get_signing_key_from_jwt.return_value = Mock(key="public-key")

        with patch("auth.jwt.decode", side_effect=jwt.InvalidSignatureError):
            with self.assertRaises(HTTPException) as raised:
                verify_clerk_token(
                    "session-token",
                    jwks_client=jwks_client,
                    issuer="https://clerk.example",
                    authorized_parties={"https://insight.example"},
                )

        self.assertEqual(raised.exception.status_code, 401)

    def test_missing_bearer_token_is_rejected(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            asyncio.run(require_authenticated_user(None))

        self.assertEqual(raised.exception.status_code, 401)

    def test_bearer_token_is_verified_before_returning_user_id(self) -> None:
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="session-token")
        with patch("auth.verify_clerk_token", return_value="user_123") as verify:
            user_id = asyncio.run(require_authenticated_user(credentials))

        self.assertEqual(user_id, "user_123")
        verify.assert_called_once_with("session-token")

    def test_every_document_endpoint_requires_a_verified_user(self) -> None:
        routes = [
            route for route in app.routes
            if isinstance(route, APIRoute) and route.path.startswith("/api/documents/")
        ]

        self.assertEqual(len(routes), 7)
        for route in routes:
            with self.subTest(path=route.path):
                dependencies = [dependency.call for dependency in route.dependant.dependencies]
                self.assertIn(require_authenticated_user, dependencies)


if __name__ == "__main__":
    unittest.main()
