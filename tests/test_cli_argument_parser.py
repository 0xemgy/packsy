import pytest
from src.cli_argument_parser import CliArgumentParser

VERSION = "0.1.0"

def test_parse_command_update():
    parser = CliArgumentParser(VERSION)
    args = parser.run(["update"])

    assert args["verbose"] is False
    assert args["command"] == "update"


def test_parse_command_install():
    parser = CliArgumentParser(VERSION)
    args = parser.run(["install"])

    assert args["verbose"] is False
    assert args["command"] == "install"


def test_parse_command_update_verbose_short():
    parser = CliArgumentParser(VERSION)
    args = parser.run(["-v", "update"])

    assert args["verbose"] is True
    assert args["command"] == "update"


def test_parse_command_update_verbose_long():
    parser = CliArgumentParser(VERSION)
    args = parser.run(["--verbose", "update"])

    assert args["verbose"] is True
    assert args["command"] == "update"


def test_parse_command_install_verbose_short():
    parser = CliArgumentParser(VERSION)
    args = parser.run(["-v", "install"])

    assert args["verbose"] is True
    assert args["command"] == "install"


def test_parse_command_install_verbose_long():
    parser = CliArgumentParser(VERSION)
    args = parser.run(["--verbose", "install"])

    assert args["verbose"] is True
    assert args["command"] == "install"

def test_parse_command_check_verbose_short():
    parser = CliArgumentParser(VERSION)
    args = parser.run(["-v", "check"])

    assert args["verbose"] is True
    assert args["command"] == "check"


def test_parse_command_check_verbose_long():
    parser = CliArgumentParser(VERSION)
    args = parser.run(["--verbose", "check"])

    assert args["verbose"] is True
    assert args["command"] == "check"

def test_parse_command_clean_verbose_short():
    parser = CliArgumentParser(VERSION)
    args = parser.run(["-v", "clean"])

    assert args["verbose"] is True
    assert args["command"] == "clean"


def test_parse_command_clean_verbose_long():
    parser = CliArgumentParser(VERSION)
    args = parser.run(["--verbose", "clean"])

    assert args["verbose"] is True
    assert args["command"] == "clean"

def test_parse_version(capsys):
    parser = CliArgumentParser(VERSION)

    with pytest.raises(SystemExit):
        parser.run(["--version"])

    captured = capsys.readouterr()

    assert f"packsy {VERSION}" in captured.out or f"packsy {VERSION}" in captured.err

def test_fail_on_invalid_command():
    parser = CliArgumentParser(VERSION)

    with pytest.raises(SystemExit) as excinfo:
        parser.run(["foobar"])

    assert excinfo.value.code == 2


def test_fail_on_missing_command():
    parser = CliArgumentParser(VERSION)

    with pytest.raises(SystemExit) as excinfo:
        parser.run([])

    assert excinfo.value.code == 2


def test_fail_on_unknown_flag():
    parser = CliArgumentParser(VERSION)

    with pytest.raises(SystemExit) as excinfo:
        parser.run(["--does-not-exist", "update"])

    assert excinfo.value.code == 2

def test_fail_on_missing_required_positional_command():
    parser = CliArgumentParser(VERSION)

    with pytest.raises(SystemExit) as excinfo:
        parser.run(["-v"])

    assert excinfo.value.code == 2
