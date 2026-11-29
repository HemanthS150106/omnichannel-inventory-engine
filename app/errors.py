class ApiError(Exception):
    """An error with a stable machine-readable code and an HTTP status."""

    status = 400
    code = "BAD_REQUEST"

    def __init__(self, detail: str = "", **extra):
        super().__init__(detail or self.code)
        self.detail = detail
        self.extra = extra

    def body(self) -> dict:
        return {"error": self.code, "detail": self.detail, **self.extra}


class OutOfStock(ApiError):
    status = 409
    code = "OUT_OF_STOCK"


class UnknownSku(ApiError):
    status = 422
    code = "UNKNOWN_SKU"


class NotFound(ApiError):
    status = 404
    code = "NOT_FOUND"


class ReservationNotActive(ApiError):
    status = 410
    code = "RESERVATION_NOT_ACTIVE"


class Unauthorized(ApiError):
    status = 401
    code = "UNAUTHORIZED"


class BadCredentials(ApiError):
    status = 401
    code = "BAD_CREDENTIALS"


class UsernameTaken(ApiError):
    status = 409
    code = "USERNAME_TAKEN"


class InvalidSignup(ApiError):
    status = 422
    code = "INVALID_SIGNUP"


class Forbidden(ApiError):
    status = 403
    code = "FORBIDDEN"
