from __future__ import annotations


class ThingFlashError(Exception):
    code: str = "THINGFLASH_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.hint = hint


class ManifestValidationError(ThingFlashError):
    code = "MANIFEST_INVALID"


class ValidationError(ThingFlashError):
    code = "VALIDATION_ERROR"


class NotFoundError(ThingFlashError):
    code = "NOT_FOUND"


class AlreadyExistsError(ThingFlashError):
    code = "ALREADY_EXISTS"
