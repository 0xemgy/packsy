class DummyLogger:
    def _format(self, level: str, message: str, file_path: str, line: int, column: int):
        if file_path:
            return f"\n    DUMMY_LOGGER: {level}: {file_path}:{line}:{column}: {level.lower()}: {message}"
        else:
            return f"\n    DUMMY_LOGGER: {level}: {message}"

    def error(self, message: str, file_path: str = "", line: int = 1, column: int = 1):
        print(self._format("ERROR", message, file_path, line, column))

    def info(self, message: str, file_path: str = "", line: int = 1, column: int = 1):
        print(self._format("INFO", message, file_path, line, column))

    def debug(self, message: str, file_path: str = "", line: int = 1, column: int = 1):
        print(self._format("DEBUG", message, file_path, line, column))
