from rest_framework.permissions import SAFE_METHODS
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken


class SafeMethodJWTAuthentication(JWTAuthentication):
    """
    JWTAuthentication that treats a stale/invalid token on a read request as anonymous.

    Stock simplejwt rejects an expired token with 401 even on public endpoints
    (IsAuthenticatedOrReadOnly), so a browser holding an old token cannot load public
    pages. Endpoints that require auth still answer 401, which makes the frontend refresh.
    Write requests keep the strict behaviour.
    """

    def authenticate(self, request):
        try:
            return super().authenticate(request)
        except InvalidToken:
            if request.method in SAFE_METHODS:
                return None
            raise
