"""Only closed error codes may cross the API boundary."""


class ApiError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


def check(condition, code="INVALID_REQUEST", status=400):
    if not condition:
        raise ApiError(status, code)
