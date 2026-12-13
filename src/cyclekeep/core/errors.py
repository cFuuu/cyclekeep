"""核心層例外；訊息直接顯示給使用者，因此以繁體中文撰寫。"""


class DomainError(Exception):
    """業務規則錯誤的基底類別。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(DomainError):
    pass


class ConflictError(DomainError):
    pass


class InvalidInputError(DomainError):
    pass
