import argparse


class CliArgumentParser:
    def __init__(self, version: str):
        self.version = version

        self.parser = argparse.ArgumentParser(
            prog="packsy",
            description="Packsy - Git Package Manager",
        )

        self.parser.add_argument(
            "--version",
            action="version",
            version=f"%(prog)s {self.version}",
        )

        self.parser.add_argument(
            "-v",
            "--verbose",
            action="store_true",
        )

        self.parser.add_argument(
            "command",
            choices=["install", "update", "check", "clean"],
        )

    def run(self, argv=None):
        args = self.parser.parse_args(argv)

        return vars(args)
